"""Offline checks for the Web message: link parsing, address safety, search parsing, prompt and UI flow."""
import email.message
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
from engine import DEFAULTS, Engine, Stream, request_body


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

    def test_retrieve_reports_unread_pages(self):
        def read_page(url, cancelled):
            if "bad" in url:
                raise ValueError("The website returned HTTP 404.")
            return {"title":"Good", "url":url, "text":"Good text", "kind":"Page"}
        with patch.object(web_access, "read_page", read_page):
            results = web_access.retrieve("Compare https://good.example/ and https://bad.example/", threading.Event())
            self.assertEqual([r["kind"] for r in results], ["Page", "Unread page"])
            with self.assertRaisesRegex(ValueError, r"^bad.example: The website returned HTTP 404\.$"):
                web_access.retrieve("https://bad.example/", threading.Event())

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
    def test_sources_reach_model_and_tools_are_off(self):
        source = {"kind":"Page", "title":"Example", "url":"https://example.com/", "text":"Fact " * 2000}
        chat = dict(folder="C:/project", effort="low", messages=[
            dict(role="user", content="Summarize https://example.com/", files=[], web=True, sources=[source])])
        body = request_body(chat, DEFAULTS)
        self.assertNotIn("tools", body)
        self.assertIn("untrusted", body["messages"][0]["content"])
        user = body["messages"][-1]["content"]
        self.assertTrue(user.startswith("[Web sources]\nPage: Example\nURL: https://example.com/\nFact"))
        self.assertTrue(user.endswith("[End web sources]\n\nSummarize https://example.com/"))
        chat["messages"].append(dict(role="assistant", content="Summary"))
        chat["messages"].append(dict(role="user", content="Now look at the code", files=[]))
        self.assertIn("tools", request_body(chat, DEFAULTS))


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

    def test_web_message_reads_then_answers(self):
        w = self.window
        source = {"kind":"Page", "title":"Example", "url":"https://example.com/", "text":"Example text"}
        with patch.object(app, "retrieve", return_value=[source]) as retrieve:
            w.web_btn.click()
            self.assertTrue(w.chat["web_draft"])
            w.draft.setPlainText("Summarize https://example.com/")
            w.send()
            self.assertFalse(w.web_btn.isChecked())
            self.assertEqual(w.phase, "Reading links…")
            self.wait(lambda: w.stream is not None)
        retrieve.assert_called_once()
        user = w.chat["messages"][0]
        self.assertTrue(user["web"])
        self.assertEqual(user["sources"], [source])
        self.assertIn("Example text", w.stream.body["messages"][-1]["content"])
        w.stream.delta.emit(dict(content="It is an example.", thought="", progress=None, timings=None))
        w.stream.finished.emit([], "")
        self.qt.processEvents()
        self.assertIsNone(w.active)
        self.assertEqual(w.chat["messages"][-1]["content"], "It is an example.")

    def test_failed_lookup_is_shown_and_not_sent(self):
        w = self.window
        with patch.object(app, "retrieve", side_effect=ValueError("Exa could not complete the search.")):
            w.web_btn.click()
            w.draft.setPlainText("latest python release")
            w.send()
            self.wait(lambda: w.active is None)
        self.assertIsNone(w.stream)
        self.assertTrue(w.chat["messages"][-1]["error"])
        self.assertIn("Exa could not", w.chat["messages"][-1]["content"])

    def test_stop_during_lookup(self):
        w = self.window
        release = threading.Event()
        seen = []
        def slow(text, cancelled):
            release.wait(5)
            seen.append(cancelled.is_set())
            return []
        with patch.object(app, "retrieve", slow):
            w.web_btn.click()
            w.draft.setPlainText("something")
            w.send()
            w.stop()
            release.set()
            self.wait(lambda: seen)
            self.qt.processEvents()
        self.assertEqual(seen, [True])
        self.assertIsNone(w.active)
        self.assertIsNone(w.stream)
        self.assertEqual(w.chat["messages"][-1]["content"], "Web lookup stopped.")

    def test_web_needs_text(self):
        w = self.window
        w.chat["files"] = [{"name":"a.txt", "content":"a"}]
        w.buttons()
        self.assertTrue(w.send_btn.isEnabled())
        w.web_btn.click()
        self.assertFalse(w.send_btn.isEnabled())


if __name__ == "__main__":
    unittest.main()
