"""Engine host with a fake llama-server. Each test uses its own data folder and host process."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent


def run(code, data, timeout=60):
    """Run client code in a child process (engine_core reads QWEN_LOCAL_DATA at import)."""
    env = {**os.environ, "QWEN_LOCAL_DATA": str(data), "QWEN_LOCAL_IDLE": "2",
           "QWEN_LOCAL_TEST_SERVER": json.dumps([sys.executable, str(HERE / "fake_llama_server.py")])}
    return subprocess.run([sys.executable, "-c", code], cwd=HERE, env=env, capture_output=True, text=True,
                          timeout=timeout)


class HostTest(unittest.TestCase):
    def setUp(self):
        self.data = Path(tempfile.mkdtemp())

    def wait_gone(self, seconds=20):
        deadline = time.monotonic() + seconds
        while (self.data / "engine.json").exists() and time.monotonic() < deadline:
            time.sleep(.5)
        return not (self.data / "engine.json").exists()

    def test_connect_starts_host_and_unloads_after_last_client(self):
        out = run("import engine_core as c, json; s=c.connect(c.load_settings()); print(json.dumps(s))", self.data)
        self.assertEqual(out.returncode, 0, out.stderr)
        state = json.loads(out.stdout)
        self.assertEqual(state["state"], "ready")
        self.assertGreater(state["port"], 0)
        # The client process has exited, so the host unloads within IDLE plus one sweep.
        self.assertTrue(self.wait_gone(), "host did not unload")

    def test_two_clients_share_one_host(self):
        code = ("import engine_core as c, json, time; s=c.connect(c.load_settings()); print(json.dumps(s)); "
                "time.sleep(3)")
        env = {**os.environ, "QWEN_LOCAL_DATA": str(self.data), "QWEN_LOCAL_IDLE": "2",
               "QWEN_LOCAL_TEST_SERVER": json.dumps([sys.executable, str(HERE / "fake_llama_server.py")])}
        procs = [subprocess.Popen([sys.executable, "-c", code], cwd=HERE, env=env, stdout=subprocess.PIPE,
                                  text=True) for _ in range(2)]
        states = [json.loads(p.communicate(timeout=60)[0]) for p in procs]
        self.assertEqual(states[0]["host_pid"], states[1]["host_pid"])
        self.assertEqual(states[0]["port"], states[1]["port"])
        self.assertTrue(self.wait_gone())

    def test_other_engine_settings_restart_the_server(self):
        code = ("import engine_core as c, json; a=c.connect(c.load_settings()); "
                "b=c.connect(c.load_settings() | {'context': 4096}); print(json.dumps([a, b]))")
        out = run(code, self.data)
        self.assertEqual(out.returncode, 0, out.stderr)
        a, b = json.loads(out.stdout)
        self.assertEqual(a["host_pid"], b["host_pid"])
        self.assertNotEqual(a["port"], b["port"])
        self.assertEqual(b["settings"]["context"], 4096)
        self.assertTrue(self.wait_gone())

    def test_status_needs_the_key(self):
        code = ("import engine_core as c, http.client; s=c.connect(c.load_settings()); "
                "h=http.client.HTTPConnection('127.0.0.1', s['control_port']); h.request('GET','/status'); "
                "print(h.getresponse().status)")
        out = run(code, self.data)
        self.assertEqual(out.stdout.strip(), "401", out.stderr)
        self.assertTrue(self.wait_gone())


if __name__ == "__main__":
    unittest.main()
