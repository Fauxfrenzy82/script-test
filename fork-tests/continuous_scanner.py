"""Low-latency Polygon block stream for KRATOS reward scanning.

WebSocket newHeads is the primary trigger. If the WebSocket endpoint is unavailable,
the watcher falls back to short-interval eth_blockNumber checks over the configured
HTTP RPC. It never signs or broadcasts transactions.
"""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.request
from typing import Callable
from polygon_rpc import polygon_rpc_urls, POLYGON_CHAIN_ID


def _rpc_http_block_number(url: str, timeout: float = 8.0) -> tuple[int, str | None]:
    request = urllib.request.Request(
        url,
        data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "eth_chainId", "params": []}).encode(),
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        chain_payload = json.loads(response.read().decode("utf-8"))
    if chain_payload.get("error") or int(chain_payload.get("result", "0x0"), 16) != POLYGON_CHAIN_ID:
        raise RuntimeError("Polygon RPC chain verification failed")
    request = urllib.request.Request(
        url,
        data=json.dumps({"jsonrpc": "2.0", "id": 2, "method": "eth_blockNumber", "params": []}).encode(),
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if payload.get("error"):
        raise RuntimeError("Polygon RPC returned an error")
    return int(payload["result"], 16), None


def _notification_head(message: str) -> tuple[int, str] | None:
    """Return (block_number, block_hash) only for a valid newHeads notification."""
    try:
        payload = json.loads(message)
        if payload.get("method") != "eth_subscription":
            return None
        result = payload.get("params", {}).get("result", {})
        number, block_hash = result.get("number"), result.get("hash")
        if not isinstance(number, str) or not isinstance(block_hash, str):
            return None
        return int(number, 16), block_hash.lower()
    except (ValueError, TypeError, AttributeError, json.JSONDecodeError):
        return None


class PolygonBlockWatcher:
    """Reconnectable newHeads watcher with an HTTP block-number fallback."""

    def __init__(
        self,
        on_block: Callable[[int, str, str], None],
        log: Callable[[str], None] = print,
        stop_event: threading.Event | None = None,
    ):
        self.on_block = on_block
        self.log = log
        self.stop_event = stop_event or threading.Event()
        self.http_urls = polygon_rpc_urls()
        self.ws_url = (
            os.getenv("POLYGON_WSS_RPC_URL")
            or "wss://polygon-bor-rpc.publicnode.com"
        ).strip()
        self.poll_seconds = max(1.0, float(os.getenv("CONTINUOUS_BLOCK_POLL_SECONDS", "2")))
        self.reconnect_min = max(1.0, float(os.getenv("CONTINUOUS_WS_RECONNECT_MIN_SECONDS", "1")))
        self.reconnect_max = max(self.reconnect_min, float(os.getenv("CONTINUOUS_WS_RECONNECT_MAX_SECONDS", "30")))
        self.last_hash: str | None = None
        self.last_number: int | None = None
        self.last_event_at: float | None = None
        self.mode = "starting"
        self._lock = threading.Lock()

    def _emit(self, number: int, block_hash: str, mode: str) -> None:
        with self._lock:
            if block_hash and block_hash == self.last_hash:
                return
            self.last_number = number
            self.last_hash = block_hash or f"height:{number}"
            self.last_event_at = time.time()
            self.mode = mode
        self.on_block(number, block_hash or f"height:{number}", mode)

    def _websocket_session(self) -> None:
        import websocket

        socket = websocket.create_connection(
            self.ws_url,
            timeout=20,
            enable_multithread=True,
            suppress_origin=True,
        )
        try:
            socket.send(json.dumps({
                "jsonrpc": "2.0", "id": 1, "method": "eth_subscribe", "params": ["newHeads"]
            }))
            socket.settimeout(20)
            subscribed = False
            while not self.stop_event.is_set():
                message = socket.recv()
                if not message:
                    raise ConnectionError("Polygon WebSocket closed")
                payload = json.loads(message)
                if payload.get("id") == 1:
                    if payload.get("error") or not payload.get("result"):
                        raise RuntimeError("Polygon newHeads subscription rejected")
                    subscribed = True
                    self.log("[continuous] Polygon newHeads subscription active")
                    continue
                head = _notification_head(message)
                if head:
                    number, block_hash = head
                    self._emit(number, block_hash, "websocket")
                elif not subscribed and payload.get("method") == "eth_subscription":
                    raise RuntimeError("Polygon subscription notification arrived before acknowledgement")
        finally:
            try:
                socket.close()
            except Exception:
                pass

    def _http_fallback(self) -> None:
        if not self.http_urls:
            self.stop_event.wait(self.poll_seconds)
            return
        failures = []
        for endpoint in self.http_urls:
            try:
                number, _ = _rpc_http_block_number(endpoint)
                if self.last_number is None or number != self.last_number:
                    self._emit(number, f"height:{number}", "http_fallback")
                return
            except Exception as exc:
                failures.append(type(exc).__name__)
        self.log("[continuous] Polygon HTTP block fallback pool unavailable: " + ",".join(failures[-5:]))

    def run(self) -> None:
        delay = self.reconnect_min
        self.log("[continuous] Polygon block watcher starting")
        while not self.stop_event.is_set():
            try:
                self._websocket_session()
                delay = self.reconnect_min
            except Exception as exc:
                self.mode = "http_fallback"
                self.log("[continuous] Polygon WebSocket reconnect: " + type(exc).__name__)
                retry_at = time.monotonic() + delay
                # Keep detecting new blocks at the configured short cadence while WS retries back off.
                while not self.stop_event.is_set() and time.monotonic() < retry_at:
                    self._http_fallback()
                    remaining = max(0.0, retry_at - time.monotonic())
                    self.stop_event.wait(min(self.poll_seconds, remaining))
                delay = min(self.reconnect_max, delay * 2)
        self.mode = "stopped"
