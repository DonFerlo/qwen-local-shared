"""Permissions, sessions, rendering and completions of qwen-local."""
import io
import os
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("QWEN_LOCAL_DATA", tempfile.mkdtemp())
from prompt_toolkit.document import Document
from rich.console import Console

import render
import sessions
from permissions import Permissions, command_prefix, matches
from tui import Completions


def text_of(renderable, width=100):
    console = Console(file=io.StringIO(), record=True, width=width, color_system=None, legacy_windows=False)
    console.print(renderable)
    return console.export_text()


class PermissionTest(unittest.TestCase):
    def setUp(self):
        self.perms = Permissions(Path(tempfile.mkdtemp()))

    def test_modes_cycle(self):
        self.assertEqual([self.perms.cycle() for _ in range(4)], ["accept_edits", "plan", "bypass", "default"])

    def test_decisions_by_mode(self):
        edit, cmd, read = ("edit_file", {}), ("run_command", {"command": "dir"}), ("read_file", {})
        table = {"default": ("ask", "ask", "allow"), "accept_edits": ("allow", "ask", "allow"),
                 "plan": ("deny", "deny", "allow"), "bypass": ("allow", "allow", "allow")}
        for mode, expected in table.items():
            self.perms.mode = mode
            self.assertEqual(tuple(self.perms.decide(*c) for c in (edit, cmd, read)), expected, mode)

    def test_command_prefixes(self):
        self.assertEqual(command_prefix("py -m unittest discover"), "py -m unittest")
        self.assertEqual(command_prefix("git status"), "git status")
        self.assertEqual(command_prefix("python hello.py"), "python")
        self.assertIsNone(command_prefix("py -m unittest; del x"))
        self.assertIsNone(command_prefix("dir | Out-File x"))

    def test_rules_never_match_chained_commands(self):
        self.assertTrue(matches("py -m unittest", "py -m unittest -v"))
        self.assertFalse(matches("py -m unittest", "py -m unittest; Remove-Item x"))
        self.assertFalse(matches("py -m unittest", "py -m unittest && del x"))
        self.assertFalse(matches("git status", "git statusx"))

    def test_rules_are_saved_per_project(self):
        folder = Path(tempfile.mkdtemp())
        Permissions(folder).allow_command("npm test")
        self.assertEqual(Permissions(folder).rules, ["npm test"])
        self.assertEqual(Permissions(folder).decide("run_command", {"command": "npm test"}), "allow")
        self.assertEqual(Permissions(Path(tempfile.mkdtemp())).rules, [])


class SessionTest(unittest.TestCase):
    def test_store_list_load(self):
        folder = Path(tempfile.mkdtemp())
        sessions.store(folder, "a", {"messages": []})  # empty sessions are not saved
        sessions.store(folder, "b", {"messages": [{"role": "user", "content": "fix the   tests"}]})
        time.sleep(.01)
        sessions.store(folder, "c", {"messages": [{"role": "user", "content": "second"}]})
        found = sessions.listing(folder)
        self.assertEqual([s["id"] for s in found], ["c", "b"])
        self.assertEqual(found[1]["title"], "fix the tests")
        self.assertEqual(sessions.load(folder, "b")["messages"][0]["content"], "fix the   tests")

    def test_titles_leave_out_attachments(self):
        folder = Path(tempfile.mkdtemp())
        text = ("I ran this command myself:\n$ dir\nx\n[exit code 0]\n\n[File: a.py]\nprint(1)\n[End file]\n\n"
                "explain a.py")
        sessions.store(folder, "x", {"messages": [{"role": "user", "content": text}]})
        self.assertEqual(sessions.listing(folder)[0]["title"], "explain a.py")


class RenderTest(unittest.TestCase):
    def test_tool_lines(self):
        self.assertEqual("Read src/a.py", text_of(render.call_title("read_file", {"path": "src/a.py"})).strip())
        self.assertIn("└ 2 lines", text_of(render.tool_result("read_file", {}, "1: a\n2: b", True)))
        self.assertIn("0 matches", text_of(render.tool_result("search_files", {}, "(no matches)", True)))
        out = text_of(render.tool_result("run_command", {}, "a\nb\n[exit code 1]", False))
        self.assertIn("✗ exit code 1", out)
        self.assertIn("✓ exit code 0", text_of(render.tool_result("run_command", {}, "ok\n[exit code 0]", True)))
        self.assertEqual('Type "Ann" into e6',
                         text_of(render.call_title("browser_act", {"action": "type", "ref": "e6", "text": "Ann"})).strip())

    def test_browser_result_shows_page_and_problems(self):
        result = "Shop\nURL: http://localhost:3000/ · HTTP 200\nDevTools: 1 console error (see browser_devtools)\n\n# Shop"
        out = text_of(render.tool_result("browser_open", {}, result, True))
        self.assertIn("Shop  http://localhost:3000/", out)
        self.assertIn("▲ 1 console error", out)

    def test_edit_diff_counts_and_line_numbers(self):
        out = text_of(render.tool_result("edit_file", {"path": "x.py"}, "Saved x.py", True,
                                         "a\nb\nc\n", "a\nB\nc\n"))
        self.assertIn("+1 -1", out)
        self.assertIn("2 - b", out)
        self.assertIn("2 + B", out)

    def test_todos(self):
        out = text_of(render.todo_list([{"content": "one", "status": "completed"},
                                        {"content": "two", "status": "in_progress"},
                                        {"content": "three", "status": "pending"}]))
        self.assertIn("1/3 done", out)
        self.assertIn("✓ one", out)
        self.assertIn("▸ two", out)
        self.assertIn("○ three", out)

    def test_declined(self):
        self.assertIn("You declined the edit to a.py",
                      text_of(render.tool_result("edit_file", {"path": "a.py"}, "declined", False)))

    def test_no_emoji_symbols(self):
        """⏺ ⏸ ✔ ⚠ are drawn as coloured emoji in Windows Terminal."""
        import inspect
        import cli
        from permissions import LABELS
        drawn = inspect.getsource(render).split('"""', 2)[2] + inspect.getsource(cli) + str(LABELS)
        for symbol in "⏺⏸✔⚠":           # (the render docstring names them, so it is left out)
            self.assertNotIn(symbol, drawn)

    def test_animations(self):
        import anim
        import cli
        self.assertEqual(len(set(anim.OCTANT.values())), 256 - 6)     # six patterns borrow a neighbour's character
        self.assertEqual(anim.OCTANT[0b11111111], "█")
        self.assertEqual(anim.OCTANT[0b00001111], "▀")
        for scene in anim.SCENES:
            for t in (0, .4, 1.3, 7.9):
                rows = anim.icon(scene, t, "#000000", "#ffffff")
                self.assertEqual([len(r) for r in rows], [anim.W] * anim.H, scene)
                self.assertTrue(any(ch != " " for r in rows for ch, _ in r), scene)
        self.assertEqual(cli.activity("web_search", {"query": "rust"}), ("web", "Searching the web", "“rust”"))
        self.assertEqual(cli.activity("browser_act", {"action": "click", "ref": "e4"}),
                         ("browser", "Controlling the browser", "Clicking e4"))
        self.assertEqual(cli.activity("browser_devtools", {"panel": "console"})[1], "Inspecting DevTools")
        self.assertIsNone(cli.activity("read_file", {"path": "a.py"}))

    def test_logo_is_two_rows(self):
        self.assertEqual(len(render.logo().plain.split("\n")), 2)


class ImageTest(unittest.TestCase):
    def test_clipboard_dib_and_scaling(self):
        from PySide6.QtCore import QBuffer, QIODevice
        from PySide6.QtGui import QColor, QImage
        from images import dib_image, image_data
        for fmt in (QImage.Format_RGB32, QImage.Format_RGB888):
            image = QImage(300, 200, fmt)
            image.fill(QColor(10, 200, 30))
            buffer = QBuffer()
            buffer.open(QIODevice.WriteOnly)
            image.save(buffer, "BMP")
            back = dib_image(bytes(buffer.data())[14:])
            self.assertEqual((back.width(), back.height()), (300, 200))
            self.assertEqual(back.pixelColor(150, 100).green(), 200)
        self.assertTrue(image_data(QImage(2560, 1440, QImage.Format_RGB32)).startswith("data:image/png;base64,"))

    def test_at_mention_attaches_images(self):
        from PySide6.QtGui import QImage
        import cli
        folder = Path(tempfile.mkdtemp()).resolve()
        QImage(40, 30, QImage.Format_RGB32).save(str(folder / "shot.png"))
        (folder / "a.txt").write_text("hello")
        console = Console(file=io.StringIO(), width=100)
        content = cli.attach_files("what is in @shot.png and @a.txt", folder, console, ["data:image/png;base64,QQ=="])
        self.assertIn("[File: a.txt]\nhello", content[0]["text"])
        self.assertEqual([p["image_url"]["url"][:22] for p in content[1:]], ["data:image/png;base64,"] * 2)
        self.assertEqual(cli.attach_files("plain", folder, console), "plain")


class CompletionTest(unittest.TestCase):
    def test_commands_and_files(self):
        folder = Path(tempfile.mkdtemp())
        (folder / "src").mkdir()
        (folder / "src" / "stats.py").write_text("")
        (folder / "node_modules").mkdir()
        (folder / "node_modules" / "stats.js").write_text("")
        done = Completions(folder, [("/help", "h"), ("/hello", "x"), ("/exit", "e")])
        names = [c.text for c in done.get_completions(Document("/he"), None)]
        self.assertEqual(names, ["/help", "/hello"])
        files = [c.text for c in done.get_completions(Document("look at @stat"), None)]
        self.assertEqual(files, ["@src/stats.py"])


if __name__ == "__main__":
    unittest.main()
