#!/usr/bin/env python3
"""Run the Beefy Foundry fork test once, then expose status and logs over HTTP."""
import json
import os
import subprocess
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

def run_test():
    STATE["status"] = "running"
    STATE["started_at"] = datetime.now(timezone.utc).isoformat()
    required = ["BEEFY_RPC_URL", "BEEFY_STRATEGY"]
    missing = [key for key in required if not os.getenv(key)]
    if missing:
        with OUTPUT_LOG.open("w", encoding="utf-8") as out:
            out.write("Missing required environment variables: " + ", ".join(missing) + "\n")
        STATE.update(status="failed", exit_code=2,
                     finished_at=datetime.now(timezone.utc).isoformat())
        return

    env = os.environ.copy()
    env.setdefault("FOUNDRY_PROFILE", "ci")
    cmd = ["forge", "test", "--match-path", "test/BeefyHarvest.t.sol", "-vvvv"]
    with OUTPUT_LOG.open("w", encoding="utf-8", buffering=1) as out:
        out.write("$ " + " ".join(cmd) + "\n")
        out.flush()
        try:
            result = subprocess.run(cmd, cwd=ROOT, env=env, stdout=out,
                                    stderr=subprocess.STDOUT, check=False)
            STATE["exit_code"] = result.returncode
            STATE["status"] = "passed" if result.returncode == 0 else "failed"
        except Exception as exc:
            out.write("\nRunner exception: " + repr(exc) + "\n")
            STATE.update(status="failed", exit_code=3)
    STATE["finished_at"] = datetime.now(timezone.utc).isoformat()

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path in ("/health", "/"):
            body = {"ok": True, "service": "beefy-fork-test", "test": STATE["status"]}
            self.respond(200, json.dumps(body), "application/json")
        elif self.path == "/status":
            self.respond(200, json.dumps(STATE), "application/json")
        elif self.path == "/logs":
            chunks = []
            for path in (OUTPUT_LOG, HARVEST_LOG):
                if path.exists():
                    chunks.append("===== " + path.name + " =====\n" + path.read_text(errors="replace"))
            self.respond(200, "\n".join(chunks) or "No logs yet.\n", "text/plain; charset=utf-8")
        else:
            self.respond(404, "Not found. Available endpoints: /health, /status, /logs\n",
                         "text/plain; charset=utf-8")

    def respond(self, code, body, content_type):
        data = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt, *args):
        print("[http] " + fmt % args, flush=True)

if __name__ == "__main__":
    threading.Thread(target=run_test, daemon=True).start()
    port = int(os.getenv("PORT", "10000"))
    print(f"HTTP service listening on 0.0.0.0:{port}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
