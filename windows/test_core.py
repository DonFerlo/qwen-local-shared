import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ["QWEN_LOCAL_DATA"] = tempfile.mkdtemp()
import engine_core
from engine_core import DEFAULTS, OLD_MODEL_DIRS, OLD_PROMPTS, load_settings, sampling, server_args


class CoreTest(unittest.TestCase):
    def test_server_args_keep_the_tuned_flags(self):
        args = server_args(DEFAULTS, "model.gguf", 1234)
        joined = " ".join(args)
        for flag in ("--load-mode none", "-ub 2048", "-b 2048", "-fa on", "-ctk q8_0", "-ctv q8_0", "-c 65536",
                     "--port 1234", "--host 127.0.0.1"):
            self.assertIn(flag, joined)
        self.assertNotIn("draft-mtp", joined)
        self.assertIn("draft-mtp", " ".join(server_args(DEFAULTS | {"mtp": True}, "m", 1)))
        self.assertEqual(server_args(DEFAULTS | {"extra": "--foo 1"}, "m", 1)[-6:-4], ["--foo", "1"])

    def test_sampling(self):
        self.assertFalse(sampling("off")["chat_template_kwargs"]["enable_thinking"])
        self.assertEqual(sampling("off")["temperature"], .7)
        self.assertTrue(sampling("low")["chat_template_kwargs"]["enable_thinking"])
        self.assertEqual(sampling("high")["chat_template_kwargs"]["reasoning_effort"], "high")

    def test_load_settings_migrates_old_values(self):
        path = engine_core.DATA / "settings.json"
        path.write_text(json.dumps({"prompt": OLD_PROMPTS[0], "directory": OLD_MODEL_DIRS[0], "context": 131072}))
        try:
            settings = load_settings()
        finally:
            path.unlink()
        self.assertEqual(settings["prompt"], DEFAULTS["prompt"])
        self.assertEqual(settings["directory"], DEFAULTS["directory"])
        self.assertEqual(settings["context"], 131072)

    def test_xml_calls(self):
        text = "Sure.<tool_call><function=read_file><parameter=path>a.py</parameter></function></tool_call>"
        cleaned, calls = engine_core.xml_calls(text, {"read_file"})
        self.assertEqual(cleaned, "Sure.")
        self.assertEqual(json.loads(calls[0]["function"]["arguments"]), {"path": "a.py"})


if __name__ == "__main__":
    unittest.main()
