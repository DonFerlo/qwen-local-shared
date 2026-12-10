"""Offline regression checks for the Windows UI, stream, and project approval gate."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication
import app
from engine import Engine, Stream
from project import run_tool


class DesktopTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])
        cls.qt.setStyleSheet(app.stylesheet(cls.qt))

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.enterContext(patch.object(app, "DATA", self.root))
        self.enterContext(patch.object(Engine, "start"))
        self.enterContext(patch.object(Stream, "run"))
        self.window = app.Window()
        self.addCleanup(self.window.close)
        self.window.model_status("ready", "Qwen4 35B · ready")

    def test_pasted_image_is_attached_and_sent(self):
        from PySide6.QtCore import QMimeData
        from PySide6.QtGui import QColor, QImage
        w = self.window
        image = QImage(64, 48, QImage.Format_RGB32)
        image.fill(QColor("blue"))
        mime = QMimeData()
        mime.setImageData(image)
        self.assertTrue(w.draft.canInsertFromMimeData(mime))
        w.draft.insertFromMimeData(mime)
        self.assertEqual(w.chat["files"][0]["name"], "Pasted image 1.png")
        self.assertFalse(app.file_icon(w.chat["files"][0]).isNull())
        self.assertEqual(w.draft.toPlainText(), "")
        self.assertTrue(w.send_btn.isEnabled())
        w.send_btn.click()
        self.qt.processEvents()
        sent = w.chat["messages"][-2 if w.chat["messages"][-1]["role"] == "assistant" else -1]
        self.assertTrue(sent["files"][0]["image"].startswith("data:image/png;base64,"))
        text = QMimeData()
        text.setText("just text")
        w.draft.insertFromMimeData(text)
        self.assertEqual(w.draft.toPlainText(), "just text")

    def test_stream_and_history_switch(self):
        w = self.window
        w.draft.setPlainText("Check Markdown")
        self.assertTrue(w.send_btn.isEnabled())
        w.send_btn.click()
        first = w.selected
        w.new_chat()
        w.stream.delta.emit(dict(content="**Hello**", thought="", progress=None, timings=None))
        w.stream.finished.emit([], "")
        self.qt.processEvents()
        self.assertFalse(w.chat["messages"])
        w.select(first)
        self.assertEqual(w.chat["messages"][-1]["content"], "**Hello**")
        self.assertEqual(json.loads((w.history / (first + ".json")).read_text())["title"], "Check Markdown")
        self.assertEqual(app.Settings(w, w.settings).result_values(), w.settings)

    def test_write_needs_approval(self):
        w = self.window
        w.set_folder(str(self.root))
        w.draft.setPlainText("Write a note")
        w.send()
        call = {"id":"a", "type":"function", "function":{"name":"write_file",
                "arguments":json.dumps({"path":"note.txt", "content":"approved"})}}
        w.stream.finished.emit([call], "")
        self.qt.processEvents()
        self.assertTrue(w.needs_approval)
        self.assertFalse((self.root / "note.txt").exists())
        w.stop()
        self.assertEqual(w.chat["messages"][-1]["role"], "tool")
        self.assertFalse((self.root / "note.txt").exists())

    def test_confined_edits(self):
        with self.assertRaises(ValueError):
            run_tool(self.root, "write_file", {"path":"../outside.txt", "content":"x"})
        path = self.root / "note.txt"
        path.write_bytes(b"one\r\ntwo\r\n")
        run_tool(self.root, "edit_file", {"path":path.name, "old_text":"one\ntwo", "new_text":"a\nb"})
        self.assertEqual(path.read_bytes(), b"a\r\nb\r\n")


if __name__ == "__main__":
    unittest.main()
