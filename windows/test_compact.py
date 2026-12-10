"""Offline checks for compaction: what the model sees after it, manual and automatic runs, stopping."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication
import app
from engine import COMPACT_PROMPT, DEFAULTS, Engine, Stream, compact_body, estimate_tokens, request_body


def turn(q, a, **extra):
    return [dict(role="user", content=q, files=[]), dict(role="assistant", content=a, thought="", **extra)]


class BodyTest(unittest.TestCase):
    def test_after_compaction_model_sees_summary_and_new_messages(self):
        chat = dict(folder="", effort="low", summary="User is planning a trip to Bled.", compacted=2,
                    messages=[*turn("old question", "old answer"), *turn("new question", "new answer")])
        body = request_body(chat, DEFAULTS)
        self.assertIn("User is planning a trip to Bled.", body["messages"][0]["content"])
        self.assertEqual([m["content"] for m in body["messages"][1:]], ["new question", "new answer"])

    def test_compact_body(self):
        chat = dict(folder="C:/p", effort="high", messages=[*turn("q1", "a1"), *turn("q2", "a2")])
        body = compact_body(chat, DEFAULTS, 2)
        self.assertNotIn("tools", body)
        self.assertEqual([m["content"] for m in body["messages"][1:]], ["q1", "a1", COMPACT_PROMPT])
        self.assertFalse(body["chat_template_kwargs"]["enable_thinking"])

    def test_attached_images_become_image_parts(self):
        from PySide6.QtGui import QColor, QImage
        image = QImage(3000, 1500, QImage.Format_RGB32)
        image.fill(QColor("red"))
        folder = Path(tempfile.mkdtemp())
        image.save(str(folder / "shot.png"))
        attached = app.attachment(folder / "shot.png")
        self.assertTrue(attached["image"].startswith("data:image/png;base64,"))
        scaled = QImage()
        import base64
        scaled.loadFromData(base64.b64decode(attached["image"].split(",", 1)[1]))
        self.assertEqual((scaled.width(), scaled.height()), (1280, 640))
        chat = dict(folder="", effort="low", messages=[
            dict(role="user", content="what is this", files=[attached, dict(name="a.txt", content="hello")])])
        content = request_body(chat, DEFAULTS)["messages"][1]["content"]
        self.assertEqual(content[0]["type"], "text")
        self.assertIn("[File: a.txt]\nhello", content[0]["text"])
        self.assertTrue(content[0]["text"].endswith("what is this"))
        self.assertEqual(content[1]["image_url"]["url"], attached["image"])
        self.assertLess(estimate_tokens(chat, DEFAULTS), 4000)

    def test_estimate_prefers_measured_tokens(self):
        chat = dict(folder="", effort="low", messages=[*turn("q", "a", context_tokens=5000)])
        self.assertEqual(estimate_tokens(chat, DEFAULTS, "x" * 320), 5100)
        chat["compacted"], chat["summary"] = 2, "s"
        self.assertLess(estimate_tokens(chat, DEFAULTS), 5000)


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

    def reply(self, text, usage=None):
        w = self.window
        w.stream.delta.emit(dict(content=text, thought="", progress=None, timings=None, usage=usage))
        w.stream.finished.emit([], "")
        self.qt.processEvents()

    def test_slash_compact(self):
        w = self.window
        w.chat["messages"] = [*turn("Plan a trip to Bled", "Sure: day one…"), *turn("Add a lake swim", "Added.")]
        w.chat["title"] = "Trip"
        w.draft.setPlainText("/compact")
        w.send()
        self.assertEqual(w.stream.body["messages"][-1]["content"], COMPACT_PROMPT)
        self.assertEqual(w.phase, "Compacting the conversation…")
        self.reply("- Trip to Bled, with a lake swim")
        self.assertIsNone(w.active)
        self.assertEqual(w.chat["summary"], "- Trip to Bled, with a lake swim")
        self.assertEqual(w.chat["compacted"], 4)
        self.assertEqual(len(w.chat["messages"]), 4)  # old messages stay visible
        self.assertEqual(w.draft.toPlainText(), "")
        w.draft.setPlainText("And day two?")
        w.send()
        body = w.stream.body
        self.assertIn("Trip to Bled, with a lake swim", body["messages"][0]["content"])
        self.assertEqual([m["content"] for m in body["messages"][1:]], ["And day two?"])

    def test_auto_compacts_before_answering_when_nearly_full(self):
        w = self.window
        w.settings["context"] = 8192
        w.chat["messages"] = [*turn("q1", "a1"), *turn("q2", "long answer", context_tokens=7000)]
        w.draft.setPlainText("next question")
        w.send()
        first = w.stream
        self.assertEqual(first.body["messages"][-1]["content"], COMPACT_PROMPT)
        self.assertNotIn("next question", [m["content"] for m in first.body["messages"]])
        self.reply("summary of q1 and q2")
        self.assertIsNot(w.stream, first)
        self.assertEqual(w.chat["compacted"], 4)
        self.assertEqual([m["content"] for m in w.stream.body["messages"][1:]], ["next question"])
        self.reply("answer", usage={"total_tokens": 900})
        self.assertEqual(w.chat["messages"][-1]["context_tokens"], 900)
        self.assertEqual(w.meter.text(), "0.9k / 8k")

    def test_auto_compacts_instead_of_dropping_long_turns(self):
        w = self.window
        w.settings["context"] = 8192
        w.chat["messages"] = [*turn("Summarize: " + "word " * 5000, "It is repetitive.", context_tokens=3800)]
        w.draft.setPlainText("next question")
        w.send()
        self.assertEqual(w.stream.body["messages"][-1]["content"], COMPACT_PROMPT)

    def test_no_auto_compact_when_off_or_small(self):
        w = self.window
        w.chat["messages"] = [*turn("q1", "a1", context_tokens=500)]
        w.draft.setPlainText("next")
        w.send()
        self.assertNotEqual(w.stream.body["messages"][-1]["content"], COMPACT_PROMPT)
        self.reply("ok")
        w.settings["auto_compact"] = False
        w.settings["context"] = 8192
        w.chat["messages"][-1]["context_tokens"] = 8000
        w.draft.setPlainText("again")
        w.send()
        self.assertEqual(w.stream.body["messages"][-1]["content"], "again")

    def test_stop_while_compacting(self):
        w = self.window
        w.chat["messages"] = [*turn("q1", "a1"), *turn("q2", "a2")]
        w.compact()
        w.stream.finished.emit([], "stopped")
        self.qt.processEvents()
        self.assertIsNone(w.active)
        self.assertNotIn("summary", w.chat)
        self.assertEqual(w.chat["messages"][-1]["content"], "Stopped while compacting the conversation.")

    def test_failed_auto_compaction_still_answers(self):
        w = self.window
        w.settings["context"] = 8192
        w.chat["messages"] = [*turn("q1", "a1"), *turn("q2", "a2", context_tokens=7000)]
        w.draft.setPlainText("next")
        w.send()
        w.stream.finished.emit([], "context exceeded")
        self.qt.processEvents()
        self.assertIsNotNone(w.stream)
        self.assertNotIn("summary", w.chat)
        self.assertEqual(w.stream.body["messages"][-1]["content"], "next")


if __name__ == "__main__":
    unittest.main()
