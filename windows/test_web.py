"""Offline checks for the Web message: link parsing, address safety, search parsing, prompt and UI flow."""
import email.message
import json
import ipaddress
import os
import socket
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication
import app
import web_access
from engine import DEFAULTS, Engine, Stream, request_body, xml_calls


def headers(kind):
    h = email.message.Message()
    h["Content-Type"] = kind
    return h


def resolving(*addresses):
    return lambda host, port, type=0: [(socket.AF_INET6 if ":" in a else socket.AF_INET, socket.SOCK_STREAM, 6, "",
                                        (a, port)) for a in addresses]


class LinkTest(unittest.TestCase):
    def test_supplied_links(self):
        text = ("Compare (https://example.com/a_(b)) and www.python.org/doc, then https://example.com/a_(b). "
                "Also [docs](https://docs.python.org/3/).")
        self.assertEqual(web_access.supplied_links(text),
                         ["https://example.com/a_(b)", "https://www.python.org/doc", "https://docs.python.org/3/"])
        self.assertEqual(web_access.supplied_links("what is new in python 3.13?"), [])

    def test_private_addresses_refused(self):
        for address in ["127.0.0.1", "10.0.0.5", "192.168.0.1", "100.64.0.1", "169.254.169.254", "::1",
                        "::ffff:127.0.0.1", "fd00::1", "0.0.0.0"]:
            with self.subTest(address), patch.object(socket, "getaddrinfo", resolving(address)):
                with self.assertRaisesRegex(ValueError, "public"):
                    web_access.public_socket(("example.com", 443), 1)

    def test_one_private_answer_refuses_host(self):
        with patch.object(socket, "getaddrinfo", resolving("93.184.215.14", "127.0.0.1")):
            with self.assertRaisesRegex(ValueError, "public"):
                web_access.public_socket(("example.com", 443), 1)

    def test_bad_links_refused_before_connecting(self):
        never = threading.Event()
        with patch.object(web_access, "public_socket", side_effect=AssertionError("connected")):
            for url in ["ftp://example.com/", "http://user:pw@example.com/", "http://example.com:8080/",
                        "file:///C:/Windows/win.ini", "http://exa\\mple.com/"]:
                with self.subTest(url), self.assertRaises(ValueError):
                    web_access.fetch(url, never)

    def test_stop_before_fetch(self):
        stopped = threading.Event()
        stopped.set()
        with self.assertRaises(InterruptedError):
            web_access.fetch("https://example.com/", stopped)


class ReadTest(unittest.TestCase):
    def test_html_page_text(self):
        page = (b"<html><head><title>Example Title</title><style>p{}</style></head><body><nav>Menu</nav>"
                b"<main><h1>Heading</h1><p>Body  text.</p><script>alert(1)</script></main>"
                b"<div><a hreflang=af href=/af>Afrikaans</a></div><div role=navigation>Deutsch</div><button>Edit</button><aside>Ad</aside>"
                b"<footer>Footer</footer></body></html>")
        with patch.object(web_access, "fetch", return_value=("https://example.com/x", headers("text/html"), page)):
            result = web_access.read_page("https://example.com/", threading.Event())
        self.assertEqual(result, {"title":"Example Title", "url":"https://example.com/x",
                                  "text":"Heading Body text.", "kind":"Page"})

    def test_binary_page_refused(self):
        with patch.object(web_access, "fetch", return_value=("https://e.com/a.pdf", headers("application/pdf"), b"%PDF")):
            with self.assertRaisesRegex(ValueError, "application/pdf"):
                web_access.read_page("https://e.com/a.pdf", threading.Event())

    def test_read_links_reports_unread_pages(self):
        def read_page(url, cancelled):
            if "bad" in url:
                raise ValueError("The website returned HTTP 404.")
            return {"title":"Good", "url":url, "text":"Good text", "kind":"Page"}
        with patch.object(web_access, "read_page", read_page):
            results = web_access.read_links("Compare https://good.example/ and https://bad.example/", threading.Event())
        self.assertEqual([r["kind"] for r in results], ["Page", "Unread page"])
        self.assertEqual(results[1]["text"], "The website returned HTTP 404.")

    def test_web_tools(self):
        never = threading.Event()
        found = [{"title":"Python 3.15.3", "url":"https://python.org/r", "text":"Released today", "kind":"Search result"}]
        with patch.object(web_access, "search", return_value=found) as search:
            out = web_access.run_web_tool("web_search", {"query":" python release "}, never, 100)
        search.assert_called_once_with("python release", never)
        self.assertEqual(out, "1. Python 3.15.3\nURL: https://python.org/r\nReleased today")
        page = {"title":"T", "url":"https://e.com/", "text":"x" * 500, "kind":"Page"}
        with patch.object(web_access, "read_page", return_value=page) as read:
            out = web_access.run_web_tool("read_page", {"url":"e.com"}, never, 100)
        read.assert_called_once_with("https://e.com", never)
        self.assertEqual(out, "T\nURL: https://e.com/\n\n" + "x" * 100)
        with self.assertRaises(ValueError):
            web_access.run_web_tool("web_search", {"query":""}, never, 100)

    def test_search_parses_exa_results(self):
        content = ("Title: First result\nURL: https://one.example/\nPublished Date: 2026-01-01\nText: First text\n\n"
                   "Title: Duplicate\nURL: https://one.example/\nText: again\n\n"
                   "Title: Second result\nURL: https://two.example/b\nText: Second text\n")
        payload = ('event: message\ndata: {"jsonrpc":"2.0","id":1,"result":{"content":[{"type":"text","text":'
                   + __import__("json").dumps(content) + '}]}}\n\n').encode()
        with patch.object(web_access, "fetch", return_value=("u", headers("text/event-stream"), payload)) as fetch:
            results = web_access.search("python release", threading.Event())
        self.assertEqual(fetch.call_args.kwargs["search_request"]["params"]["arguments"]["query"], "python release")
        self.assertEqual([(r["title"], r["url"]) for r in results],
                         [("First result", "https://one.example/"), ("Second result", "https://two.example/b")])
        self.assertEqual(results[0]["text"], "Published Date: 2026-01-01\nText: First text")

    def test_search_errors(self):
        payload = b'{"jsonrpc":"2.0","id":1,"result":{"isError":true,"content":[]}}'
        with patch.object(web_access, "fetch", return_value=("u", headers("application/json"), payload)):
            with self.assertRaisesRegex(ValueError, "Exa"):
                web_access.search("x", threading.Event())


class PromptTest(unittest.TestCase):
    def test_pasted_sources_reach_model(self):
        source = {"kind":"Page", "title":"Example", "url":"https://example.com/", "text":"Fact " * 2000}
        chat = dict(folder="", effort="low", messages=[
            dict(role="user", content="Summarize https://example.com/", files=[], sources=[source])])
        body = request_body(chat, DEFAULTS)
        self.assertIn("untrusted", body["messages"][0]["content"])
        user = body["messages"][-1]["content"]
        self.assertTrue(user.startswith("[Web sources]\nPage: Example\nURL: https://example.com/\nFact"))
        self.assertTrue(user.endswith("[End web sources]\n\nSummarize https://example.com/"))

    def test_tools_offered(self):
        chat = dict(folder="", effort="low", messages=[dict(role="user", content="hi", files=[])])
        names = lambda body: [t["function"]["name"] for t in body.get("tools", [])]
        body = request_body(chat, DEFAULTS)
        web = ["web_search", "read_page", "browser_open", "browser_act", "browser_snapshot", "browser_devtools"]
        self.assertEqual(names(body), web)
        self.assertIn("Today is ", body["messages"][0]["content"])
        self.assertNotIn("tools", request_body(chat, DEFAULTS | {"web": False}))
        self.assertNotIn("web_search", request_body(chat, DEFAULTS | {"web": False})["messages"][0]["content"])
        chat["folder"] = "C:/project"
        self.assertEqual(names(request_body(chat, DEFAULTS))[-6:], web)
        self.assertIn("Tor", request_body(chat, DEFAULTS | {"tor": True})["messages"][0]["content"])
        self.assertIn("read_file", names(request_body(chat, DEFAULTS)))

    def test_xml_web_call(self):
        text, calls = xml_calls("<tool_call>\n<function=web_search>\n<parameter=query>\nf1 champion\n</parameter>\n"
                                "</function>\n</tool_call>")
        self.assertEqual(text, "")
        self.assertEqual(json.loads(calls[0]["function"]["arguments"]), {"query":"f1 champion"})


class WindowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.enterContext(patch.object(app, "DATA", Path(temp.name)))
        self.enterContext(patch.object(Engine, "start"))
        self.enterContext(patch.object(Stream, "run"))
        self.window = app.Window()
        self.addCleanup(self.window.close)
        self.window.model_status("ready", "ready")

    def wait(self, condition):
        for _ in range(200):
            self.qt.processEvents()
            if condition():
                return
            threading.Event().wait(.01)
        self.fail("timed out")

    def say(self, text):
        self.window.draft.setPlainText(text)
        self.window.send()

    def test_pasted_link_is_read_first(self):
        w = self.window
        source = {"kind":"Page", "title":"Example", "url":"https://example.com/", "text":"Example text"}
        with patch.object(app, "read_links", return_value=[source]) as read_links:
            self.say("Summarize https://example.com/")
            self.assertEqual(w.phase, "Reading links…")
            self.wait(lambda: w.stream is not None)
        read_links.assert_called_once()
        self.assertEqual(w.chat["messages"][0]["sources"], [source])
        self.assertIn("Example text", w.stream.body["messages"][-1]["content"])
        w.stream.finished.emit([], "")
        self.qt.processEvents()
        w.regenerate()
        read_links.assert_called_once()

    def test_plain_question_goes_straight_to_model(self):
        w = self.window
        with patch.object(app, "read_links") as read_links:
            self.say("What is 2 + 2?")
        read_links.assert_not_called()
        self.assertIsNotNone(w.stream)

    def test_links_not_read_when_web_is_off(self):
        w = self.window
        w.settings["web"] = False
        with patch.object(app, "read_links") as read_links:
            self.say("Summarize https://example.com/")
        read_links.assert_not_called()
        self.assertNotIn("tools", w.stream.body)

    def test_model_searches_on_its_own(self):
        w = self.window
        self.say("Who is the current F1 champion?")
        first = w.stream
        call = {"id":"s", "type":"function", "function":{"name":"web_search", "arguments":json.dumps({"query":"F1 champion"})}}
        with patch.object(app, "run_web_tool", return_value="1. Champion\nURL: https://f1.example/") as tool:
            first.finished.emit([call], "")
            self.qt.processEvents()
            self.assertFalse(getattr(w, "needs_approval", False))
            self.wait(lambda: w.stream is not None and w.stream is not first)
        self.assertEqual(tool.call_args.args[:2], ("web_search", {"query":"F1 champion"}))
        result = [m for m in w.chat["messages"] if m["role"] == "tool"][-1]
        self.assertEqual((result["name"], result["content"]), ("web_search", "1. Champion\nURL: https://f1.example/"))
        self.assertEqual(w.stream.body["messages"][-1]["role"], "tool")

    def test_project_tool_without_folder_is_refused(self):
        w = self.window
        self.say("Read my notes")
        call = {"id":"r", "type":"function", "function":{"name":"read_file", "arguments":json.dumps({"path":"app.py"})}}
        first = w.stream
        first.finished.emit([call], "")
        self.wait(lambda: w.stream is not first and w.stream is not None)
        result = [m for m in w.chat["messages"] if m["role"] == "tool"][-1]
        self.assertEqual(result["content"], "Error: No project folder is connected.")

    def test_stop_during_link_reading(self):
        w = self.window
        release = threading.Event()
        seen = []
        def slow(text, cancelled):
            release.wait(5)
            seen.append(cancelled.is_set())
            return []
        with patch.object(app, "read_links", slow):
            self.say("Read https://example.com/")
            w.stop()
            release.set()
            self.wait(lambda: seen)
            self.qt.processEvents()
        self.assertEqual(seen, [True])
        self.assertIsNone(w.active)
        self.assertIsNone(w.stream)
        self.assertEqual(w.chat["messages"][-1]["content"], "Web lookup stopped.")

    def test_stop_during_web_tool(self):
        w = self.window
        self.say("Latest news?")
        call = {"id":"s", "type":"function", "function":{"name":"web_search", "arguments":json.dumps({"query":"news"})}}
        def slow(name, args, cancelled, limit):
            cancelled.wait(5)
            raise InterruptedError("Stopped")
        with patch.object(app, "run_web_tool", slow):
            w.stream.finished.emit([call], "")
            self.qt.processEvents()
            w.stop()
            self.wait(lambda: w.active is None)
        self.assertEqual(w.chat["messages"][-1]["content"], "Error: Stopped")


if __name__ == "__main__":
    unittest.main()
