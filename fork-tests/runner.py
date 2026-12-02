#!/usr/bin/env python3
"""Run the Beefy Foundry fork test once, then expose status and logs over HTTP."""
import json
import os
import subprocess
import sys
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LOG_DIR = ROOT / "logs"
LOG_DIR.mkdir(exist_ok=True)
OUTPUT_LOG = LOG_DIR / "forge-output.log"
HARVEST_LOG = LOG_DIR / "beefy-harvest.log"
STATE = {"status": "starting", "started_at": None, "finished_at": None, "exit_code": None}
STATE_LOCK = threading.Lock()

def set_state(**values):
    with STATE_LOCK:
        STATE.update(values)

def run_test():
    set_state(status="running", started_at=datetime.now(timezone.utc).isoformat())
    required = ["BEEFY_RPC_URL", "BEEFY_STRATEGY"]
    missing = [key for key in required if not os.getenv(key)]
    if missing:
        message = "Missing required environment variables: " + ", ".join(missing)
        OUTPUT_LOG.write_text(message + "\n", encoding="utf-8")
        print(message, flush=True)
        set_state(status="failed", exit_code=2,
                  finished_at=datetime.now(timezone.utc).isoformat())
        return

    env = os.environ.copy()
    env.setdefault("FOUNDRY_PROFILE", "ci")
    cmd = ["forge", "test", "--match-path", "test/BeefyHarvest.t.sol", "-vvvv"]
    print("[test] Starting fork test: " + " ".join(cmd), flush=True)
    print("[test] RPC configured; strategy=" + os.environ["BEEFY_STRATEGY"], flush=True)
    exit_code = 3
    try:
        with OUTPUT_LOG.open("w", encoding="utf-8", buffering=1) as out:
            out.write("$ " + " ".join(cmd) + "\n")
            out.flush()
            proc = subprocess.Popen(
                cmd, cwd=ROOT, env=env, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, bufsize=1
            )
            assert proc.stdout is not None
            for line in proc.stdout:
                out.write(line)
                out.flush()
                print("[forge] " + line, end="", flush=True)
            exit_code = proc.wait()
    except Exception as exc:
        message = "Runner exception: " + repr(exc)
        with OUTPUT_LOG.open("a", encoding="utf-8") as out:
            out.write("\n" + message + "\n")
        print("[test] " + message, flush=True)

    finished = datetime.now(timezone.utc).isoformat()
    status = "passed" if exit_code == 0 else "failed"
    set_state(status=status, exit_code=exit_code, finished_at=finished)
    print(f"[test] Finished status={status} exit_code={exit_code}", flush=True)

class Handler(BaseHTTPRequestHandler):
    def _handle(self, head_only=False):
        if self.path in ("/health", "/"):
            body = json.dumps({"ok": True, "service": "beefy-fork-test", "test": STATE["status"]})
            self.respond(200, body, "application/json", head_only)
        elif self.path == "/status":
            self.respond(200, json.dumps(STATE), "application/json", head_only)
        elif self.path == "/logs":
            chunks = []
            for path in (OUTPUT_LOG, HARVEST_LOG):
                if path.exists():
                    chunks.append("===== " + path.name + " =====\n" + path.read_text(errors="replace"))
            self.respond(200, "\n".join(chunks) or "No logs yet.\n",
                         "text/plain; charset=utf-8", head_only)
        else:
            self.respond(404, "Not found. Available endpoints: /health, /status, /logs\n",
                         "text/plain; charset=utf-8", head_only)

    def do_GET(self):
        self._handle(False)

    def do_HEAD(self):
        self._handle(True)

    def respond(self, code, body, content_type, head_only=False):
        data = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if not head_only:
            self.wfile.write(data)

    def log_message(self, fmt, *args):
        print("[http] " + fmt % args, flush=True)

if __name__ == "__main__":
    threading.Thread(target=run_test, daemon=True, name="beefy-fork-test").start()
    port = int(os.getenv("PORT", "10000"))
    print(f"HTTP service listening on 0.0.0.0:{port}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
