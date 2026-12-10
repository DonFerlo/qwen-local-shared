"""Background owner of llama-server, shared by the Qwen Local app and the qwen-local CLI.

Started on demand by a client (engine_core.ensure_host). Publishes its state in engine.json, answers
GET /status and POST /restart on 127.0.0.1, and unloads the model and exits once no client process is left.
"""
import json
import msvcrt
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import psutil
import win32job

from engine_core import (CLIENTS, DATA, STATE, alive, engine_settings, load_settings, save, server_args,
                         verified_model)

IDLE = float(os.environ.get("QWEN_LOCAL_IDLE", "10"))  # seconds without clients before unloading
# Tests replace llama-server with a fake; the model is then not verified.
TEST_SERVER = json.loads(os.environ["QWEN_LOCAL_TEST_SERVER"]) if os.environ.get("QWEN_LOCAL_TEST_SERVER") else None


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Host:
    def __init__(self):
        self.key = secrets.token_urlsafe(32)
        self.lock = threading.Lock()
        self.epoch = 0
        self.proc = None
        self.state = dict(host_pid=os.getpid(), control_port=0, port=0, key=self.key, state="loading",
                          message="Starting the engine…", settings=engine_settings(load_settings()))
        self.job = win32job.CreateJobObject(None, "")
        info = win32job.QueryInformationJobObject(self.job, win32job.JobObjectExtendedLimitInformation)
        info["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(self.job, win32job.JobObjectExtendedLimitInformation, info)

    def publish(self, **changes):
        with self.lock:
            self.state.update(changes)
            save(STATE, self.state)

    def stop_server(self):
        with self.lock:
            self.epoch += 1
            proc, self.proc = self.proc, None
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()

    def start_server(self, settings):
        self.stop_server()
        self.publish(state="loading", message="Checking model files…", settings=settings, port=0)
        threading.Thread(target=self.serve, args=(self.epoch, settings), daemon=True).start()

    def serve(self, token, settings):
        try:
            full = load_settings() | settings
            model = "test-model" if TEST_SERVER else verified_model(full["directory"])
            for attempt in range(2):
                port = free_port()
                args = server_args(full, model, port)
                if TEST_SERVER:
                    args = [*TEST_SERVER, "--port", str(port)]
                with self.lock:
                    if token != self.epoch:
                        return
                    with (DATA / "server.log").open("w", encoding="utf-8") as log:
                        self.proc = process = subprocess.Popen(
                            args, stdout=log, stderr=subprocess.STDOUT,
                            env={**os.environ, "LLAMA_API_KEY": self.key, "LLAMA_LOG_COLORS": "off"},
                            creationflags=subprocess.CREATE_NO_WINDOW)
                    win32job.AssignProcessToJobObject(self.job, int(process._handle))
                self.publish(message="Loading Qwen4 35B…", port=port)
                ready = False
                deadline = time.monotonic() + 600
                low_memory_since = None
                while process.poll() is None and token == self.epoch:
                    # Exclude reclaimable file cache. A brief dip during model loading is normal.
                    if psutil.virtual_memory().available < 512 * 1024**2:
                        low_memory_since = low_memory_since or time.monotonic()
                        if time.monotonic() - low_memory_since >= 5:
                            process.terminate()
                            process.wait()
                            raise RuntimeError("The engine stopped because Windows is low on available RAM. "
                                               "Close a memory-heavy app or reduce the context length, then retry.")
                    else:
                        low_memory_since = None
                    if not ready:
                        ready = healthy(port, self.key)
                        if ready:
                            self.publish(state="ready", message="Qwen4 35B · ready")
                        elif time.monotonic() > deadline:
                            process.terminate()
                            process.wait()
                            raise RuntimeError("The engine did not finish loading. See Settings → Model → Show engine log.")
                    time.sleep(.5)
                if token != self.epoch or ready or attempt:
                    break
                # A load can fail when Windows briefly lacks memory, e.g. right after another model exited.
                self.publish(message="Loading failed; trying once more…")
                time.sleep(3)
            if token == self.epoch:
                raise RuntimeError("The engine stopped. Open Settings → Model → Engine log for details.")
        except Exception as exc:
            if token == self.epoch:
                self.publish(state="failed", message=str(exc), port=0)

    def clients(self):
        CLIENTS.mkdir(exist_ok=True)
        left = 0
        for entry in CLIENTS.iterdir():
            if alive(entry.name):
                left += 1
            else:
                entry.unlink(missing_ok=True)
        return left

    def run(self):
        control = ThreadingHTTPServer(("127.0.0.1", 0), handler(self))
        threading.Thread(target=control.serve_forever, daemon=True).start()
        self.publish(control_port=control.server_address[1])
        self.start_server(self.state["settings"])
        idle_since = None
        try:
            while True:
                if self.clients():
                    idle_since = None
                else:
                    idle_since = idle_since or time.monotonic()
                    if time.monotonic() - idle_since >= IDLE:
                        return
                time.sleep(min(2, IDLE / 2))
        finally:
            self.stop_server()
            STATE.unlink(missing_ok=True)
            control.shutdown()


def healthy(port, key):
    import http.client
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
    try:
        headers = {"Authorization": "Bearer " + key}
        conn.request("GET", "/health", headers=headers)
        reply = conn.getresponse()
        if reply.status != 200:
            return False
        reply.read()
        conn.request("GET", "/v1/models", headers=headers)
        reply = conn.getresponse()
        return reply.status == 200 and any(m["id"] == "local" for m in json.load(reply)["data"])
    except (OSError, ValueError, KeyError):
        return False
    finally:
        conn.close()


def handler(host):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, status, data):
            body = json.dumps(data).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def authorized(self):
            if self.headers.get("Authorization") == "Bearer " + host.key:
                return True
            self.reply(401, {"error": "unauthorized"})
            return False

        def do_GET(self):
            if not self.authorized():
                return
            if self.path == "/status":
                with host.lock:
                    self.reply(200, dict(host.state))
            else:
                self.reply(404, {"error": "not found"})

        def do_POST(self):
            if not self.authorized():
                return
            if self.path != "/restart":
                return self.reply(404, {"error": "not found"})
            try:
                wanted = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                settings = engine_settings(host.state["settings"] | wanted)
            except (ValueError, KeyError, TypeError):
                return self.reply(400, {"error": "bad settings"})
            host.start_server(settings)
            with host.lock:
                self.reply(200, dict(host.state))
    return Handler


def main():
    lock = open(DATA / "host.lock", "a+")
    try:
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        return 0  # another host is running
    Host().run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
