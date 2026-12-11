"""The model's browser, against a small local site, with the real Brave. Skipped where no Brave or Edge is installed."""
import http.server
import json
import os
import re
import tempfile
import threading
import unittest
from pathlib import Path

os.environ.setdefault("QWEN_LOCAL_DATA", tempfile.mkdtemp())
import browser
from browser import compact

PAGE = """<!doctype html><html><head><title>Shop test</title></head><body>
<h1>Tiny shop</h1>
<p>Welcome to the tiny shop.</p>
<a href="/about">About us</a>
<form id="f" onsubmit="event.preventDefault(); document.getElementById('out').textContent = 'Hello ' + document.getElementById('name').value;">
  <label for="name">Your name</label><input id="name">
  <select id="size" aria-label="Size"><option>Small</option><option>Large</option></select>
  <button type="submit">Greet</button>
</form>
<p id="out">nobody yet</p>
<button onclick="null.boom()">Broken button</button>
<script>
  localStorage.setItem('cart', '3 items');
  console.log('page ready');
  fetch('/api/stock').then(r => r.json()).then(d => console.log('stock', d.left));
  fetch('/missing.js');
</script>
</body></html>"""


class Site(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/":
            body, kind, code = PAGE.encode(), "text/html", 200
        elif self.path == "/about":
            body, kind, code = b"<title>About</title><h1>About the shop</h1>", "text/html", 200
        elif self.path == "/api/stock":
            body, kind, code = json.dumps({"left": 7}).encode(), "application/json", 200
        else:
            body, kind, code = b"not here", "text/plain", 404
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def ref(snapshot, pattern):
    match = re.search(pattern + r'[^\n]*\[([a-z0-9]+)\]', snapshot)
    assert match, f"{pattern!r} not in snapshot:\n{snapshot}"
    return match.group(1)


class CompactTest(unittest.TestCase):
    def test_keeps_text_and_controls_and_drops_structure(self):
        raw = """- generic [ref=e1]:
  - heading "Tiny shop" [level=1] [ref=e2]
  - paragraph [ref=e3]: Welcome to the tiny shop.
  - link "About us" [ref=e4] [cursor=pointer]:
    - /url: /about
    - generic [ref=e9]: About us
  - textbox "Your name" [ref=e5]: Ann
  - checkbox "Gift" [checked] [ref=e6]
  - generic [aria-hidden] [ref=e7]:
    - text: hidden
  - button "Greet" [ref=e8] [cursor=pointer]"""
        self.assertEqual(compact(raw).splitlines(), [
            "# Tiny shop", "Welcome to the tiny shop.", 'link "About us" [e4] → /about',
            'textbox "Your name" [e5] value="Ann"', 'checkbox "Gift" [e6] (checked)', 'button "Greet" [e8]'])


@unittest.skipUnless(any(p.is_file() for p in browser.BROWSERS), "no Brave or Edge on this machine")
class BrowserTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_port}/"

    @classmethod
    def tearDownClass(cls):
        browser.BROWSER.run("browser_open", {"url": "about:blank"})
        cls.server.shutdown()

    def run_tool(self, name, **args):
        return browser.run_browser_tool(name, args)

    def test_open_shows_the_page_and_devtools_problems(self):
        page = self.run_tool("browser_open", url=self.url)
        self.assertIn("Shop test", page)
        self.assertIn("HTTP 200", page)
        self.assertIn("# Tiny shop", page)
        self.assertIn("Welcome to the tiny shop.", page)
        self.assertIn("1 failed request", page)    # /missing.js
        self.assertNotIn("Broken", page.split("\n\n")[0])  # nothing clicked yet, so no error yet

    def test_type_select_and_click(self):
        page = self.run_tool("browser_open", url=self.url)
        self.run_tool("browser_act", action="type", ref=ref(page, 'textbox "Your name"'), text="Ann")
        self.run_tool("browser_act", action="select", ref=ref(page, 'combobox "Size"'), text="Large")
        after = self.run_tool("browser_act", action="click", ref=ref(page, 'button "Greet"'))
        self.assertIn("Hello Ann", after)
        size = self.run_tool("browser_devtools", panel="eval", expression="document.getElementById('size').value")
        self.assertEqual(size, "Large")

    def test_following_a_link_changes_the_page(self):
        page = self.run_tool("browser_open", url=self.url)
        after = self.run_tool("browser_act", action="click", ref=ref(page, 'link "About us"'))
        self.assertIn("the page changed", after)
        self.assertIn("# About the shop", after)
        back = self.run_tool("browser_act", action="back")
        self.assertIn("Tiny shop", back)

    def test_console_network_storage_and_security(self):
        page = self.run_tool("browser_open", url=self.url)
        clicked = self.run_tool("browser_act", action="click", ref=ref(page, 'button "Broken button"'))
        self.assertIn("1 console error", clicked)
        console = self.run_tool("browser_devtools", panel="console")
        self.assertIn("[pageerror]", console)
        self.assertIn("page ready", console)
        self.assertIn("stock 7", console)
        network = self.run_tool("browser_devtools", panel="network")
        self.assertRegex(network, r"GET 404 \w+ .*missing\.js")
        detail = self.run_tool("browser_devtools", panel="network", filter="/api/stock")
        self.assertIn("Response body:", detail)
        self.assertIn('"left": 7', detail)
        storage = self.run_tool("browser_devtools", panel="storage")
        self.assertIn("cart = 3 items", storage)
        security = self.run_tool("browser_devtools", panel="security")
        self.assertIn("x-frame-options: DENY", security)
        self.assertIn("content-security-policy: (missing)", security)
        self.assertIn("Time to first byte", self.run_tool("browser_devtools", panel="performance"))
        self.assertIn("<h1>Tiny shop</h1>", self.run_tool("browser_devtools", panel="elements", selector="body"))

    def test_find_and_stale_refs(self):
        self.run_tool("browser_open", url=self.url)
        found = self.run_tool("browser_snapshot", find="greet").split("\n\n", 1)[1]
        self.assertEqual(found, 'button "Greet" [' + ref(self.run_tool("browser_snapshot"), 'button "Greet"') + "]")
        with self.assertRaisesRegex(RuntimeError, "latest"):
            self.run_tool("browser_act", action="click", ref="e999")

    def test_agent_uses_the_browser_without_asking(self):
        from test_agent import FakeServer, Recorder, answer, DEFAULTS
        from agent import Agent
        from permissions import Permissions
        server = FakeServer([answer(calls=[("browser_open", {"url": self.url})]), answer("It is a tiny shop.")])
        self.addCleanup(server.close)
        folder = Path(tempfile.mkdtemp())
        perms = Permissions(folder)
        perms.path, perms.rules = folder / ".perms.json", []
        bot = Agent(folder, DEFAULTS, server.port, "k", Recorder([]), perms)
        self.assertEqual(bot.turn("What is this site about?"), "It is a tiny shop.")
        self.assertIn("# Tiny shop", bot.messages[2]["content"])
        self.assertIn("browser_open", [t["function"]["name"] for t in server.bodies[0]["tools"]])


if __name__ == "__main__":
    unittest.main()
