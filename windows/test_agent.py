import json
import os
import tempfile
import threading
import time
import unittest
import unittest.mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

os.environ.setdefault("QWEN_LOCAL_DATA", tempfile.mkdtemp())
import agent
from agent import Agent, Interrupted, UI, run_command
from engine_core import DEFAULTS
from permissions import Permissions


def answer(text="", calls=(), prompt_tokens=100):
    """SSE events for one completion: text in two chunks, then tool calls, then usage."""
    events = []
    if text:
        half = len(text) // 2
        events += [{"choices": [{"delta": {"content": part}}]} for part in (text[:half], text[half:]) if part]
    for i, (name, args) in enumerate(calls):
        events.append({"choices": [{"delta": {"tool_calls": [
            {"index": i, "id": f"c{i}", "function": {"name": name, "arguments": json.dumps(args)}}]}}]})
    events.append({"choices": [], "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": 10},
                   "timings": {"predicted_per_second": 30.0}})
    return events


class FakeServer:
    def __init__(self, script):
        self.script, self.bodies = list(script), []
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                server.bodies.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                events = server.script.pop(0)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for event in events:
                    self.wfile.write(b"data: " + json.dumps(event).encode() + b"\n\n")
                self.wfile.write(b"data: [DONE]\n\n")

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.port = self.httpd.server_address[1]

    def close(self):
        self.httpd.shutdown()


class Recorder(UI):
    def __init__(self, answers=(), plan_answers=(), stop_after=None):
        self.answers, self.plan_answers, self.log, self.text = list(answers), list(plan_answers), [], ""
        self.stop_after, self.ticks, self.items = stop_after, 0, None

    def tick(self):
        self.ticks += 1
        if self.stop_after and self.ticks >= self.stop_after:
            raise KeyboardInterrupt

    def todos(self, items):
        self.items = items

    def approve_plan(self, plan):
        self.log.append(("plan", plan))
        answer = self.plan_answers.pop(0)
        return answer if isinstance(answer, tuple) else (answer, "")

    def delta(self, kind, text):
        if kind == "content":
            self.text += text

    def approve(self, name, args, rule):
        self.log.append(("approve", name, rule))
        answer = self.answers.pop(0)
        return answer if isinstance(answer, tuple) else (answer, "")

    def tool_finished(self, name, args, result, ok):
        self.log.append((name, ok))

    def notice(self, text):
        self.log.append(("notice", text))


class AgentTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        (self.folder / "a.txt").write_text("hello\n")

    def make(self, script, answers=(), mode="default", plan_answers=(), stop_after=None, **settings):
        self.server = FakeServer(script)
        self.addCleanup(self.server.close)
        self.ui = Recorder(answers, plan_answers, stop_after)
        perms = Permissions(self.folder, mode)
        perms.path = self.folder / ".perms.json"
        perms.rules = []
        return Agent(self.folder, DEFAULTS | settings, self.server.port, "k", self.ui, perms)

    def test_reads_a_file_then_answers(self):
        bot = self.make([answer(calls=[("read_file", {"path": "a.txt"})]), answer("It says hello.")])
        self.assertEqual(bot.turn("What is in a.txt?"), "It says hello.")
        tool_result = bot.messages[2]
        self.assertEqual(tool_result["role"], "tool")
        self.assertIn("1: hello", tool_result["content"])
        self.assertEqual(self.ui.log, [("read_file", True)])  # reading needs no approval
        self.assertIn("run_command", [t["function"]["name"] for t in self.server.bodies[0]["tools"]])

    def test_edit_needs_approval_and_decline_is_reported(self):
        edit = ("edit_file", {"path": "a.txt", "old_text": "hello", "new_text": "bye"})
        bot = self.make([answer(calls=[edit]), answer("OK, I left it.")], answers=["no"])
        bot.turn("Change it")
        self.assertEqual((self.folder / "a.txt").read_text(), "hello\n")
        self.assertIn("The user declined this action", bot.messages[2]["content"])

    def test_always_skips_later_approvals_of_the_same_kind(self):
        first = ("edit_file", {"path": "a.txt", "old_text": "hello", "new_text": "hi"})
        second = ("write_file", {"path": "b.txt", "content": "new"})
        bot = self.make([answer(calls=[first]), answer(calls=[second]), answer("Done.")], answers=["always"])
        bot.turn("Edit both")
        self.assertEqual((self.folder / "a.txt").read_text(), "hi\n")
        self.assertEqual((self.folder / "b.txt").read_text(), "new")
        self.assertEqual([x for x in self.ui.log if x[0] == "approve"], [("approve", "edit_file", None)])
        self.assertEqual(bot.permissions.mode, "accept_edits")

    def test_paths_outside_the_folder_are_refused(self):
        bot = self.make([answer(calls=[("read_file", {"path": "../secret.txt"})]), answer("Cannot.")])
        bot.turn("Read it")
        self.assertIn("outside", bot.messages[2]["content"])

    def test_repeated_calls_stop_the_turn(self):
        same = answer(calls=[("list_directory", {"path": "."})])
        bot = self.make([same] * agent.MAX_REPEATS)
        self.assertIsNone(bot.turn("Loop"))
        self.assertTrue(any(x[0] == "notice" and "same arguments" in x[1] for x in self.ui.log))
        # Every tool call has a reply, so the conversation stays valid.
        calls = sum(len(m.get("tool_calls", [])) for m in bot.messages)
        self.assertEqual(calls, sum(m["role"] == "tool" for m in bot.messages))

    def test_step_limit(self):
        script = [answer(calls=[("read_file", {"path": "a.txt", "start_line": i + 1})]) for i in range(3)]
        bot = self.make(script)
        agent.MAX_STEPS, saved = 3, agent.MAX_STEPS
        try:
            self.assertIsNone(bot.turn("Go"))
        finally:
            agent.MAX_STEPS = saved
        self.assertTrue(any(x[0] == "notice" and "3 tool steps" in x[1] for x in self.ui.log))

    def test_compacts_when_the_context_is_nearly_full(self):
        bot = self.make([answer("First.", prompt_tokens=90000), answer("## Notes\nuser likes short answers"),
                         answer("Second.")])
        bot.turn("one")
        bot.turn("two")
        self.assertIn("user likes short answers", bot.summary)
        self.assertEqual(bot.messages[0], {"role": "user", "content": "two"})
        self.assertNotIn("tools", self.server.bodies[1])
        self.assertIn("user likes short answers", self.server.bodies[2]["messages"][0]["content"])

    def test_reads_agents_md(self):
        (self.folder / "AGENTS.md").write_text("Always use tabs.")
        bot = self.make([answer("ok")])
        bot.turn("hi")
        self.assertIn("Always use tabs.", self.server.bodies[0]["messages"][0]["content"])

    def test_xml_tool_calls_in_text_are_run(self):
        text = "<tool_call><function=read_file><parameter=path>a.txt</parameter></function></tool_call>"
        bot = self.make([answer(text), answer("Read it.")])
        bot.turn("read")
        self.assertIn("1: hello", bot.messages[2]["content"])

    def test_decline_feedback_reaches_the_model(self):
        edit = ("edit_file", {"path": "a.txt", "old_text": "hello", "new_text": "bye"})
        bot = self.make([answer(calls=[edit]), answer("OK.")], answers=[("no", "use goodbye instead")])
        bot.turn("Change it")
        self.assertIn("use goodbye instead", bot.messages[2]["content"])

    def test_always_saves_a_command_rule(self):
        cmd = ("run_command", {"command": "Write-Output hi"})
        bot = self.make([answer(calls=[cmd]), answer(calls=[cmd]), answer("Done.")], answers=["always"])
        bot.turn("Run it twice")
        self.assertEqual(bot.permissions.rules, ["Write-Output hi"])
        self.assertEqual(len([x for x in self.ui.log if x[0] == "approve"]), 1)
        self.assertIn("hi", bot.messages[-2]["content"])

    def test_plan_mode_is_read_only_and_offers_exit_plan_mode(self):
        edit = ("edit_file", {"path": "a.txt", "old_text": "hello", "new_text": "bye"})
        plan = ("exit_plan_mode", {"plan": "1. Change hello to bye"})
        bot = self.make([answer(calls=[edit]), answer(calls=[plan]), answer(calls=[edit]), answer("Done.")],
                        mode="plan", plan_answers=["auto"])
        bot.turn("Plan the change")
        names = [t["function"]["name"] for t in self.server.bodies[0]["tools"]]
        self.assertIn("exit_plan_mode", names)
        self.assertNotIn("edit_file", names)
        self.assertIn("Plan mode is on", bot.messages[2]["content"])
        self.assertEqual(bot.permissions.mode, "accept_edits")
        self.assertEqual((self.folder / "a.txt").read_text(), "bye\n")  # edited without asking after approval
        self.assertIn("edit_file", [t["function"]["name"] for t in self.server.bodies[2]["tools"]])

    def test_keep_planning_returns_feedback(self):
        plan = ("exit_plan_mode", {"plan": "1. Do it"})
        bot = self.make([answer(calls=[plan]), answer("Revised.")], mode="plan", plan_answers=[("keep", "add tests")])
        bot.turn("Plan")
        self.assertIn("add tests", bot.messages[2]["content"])
        self.assertEqual(bot.permissions.mode, "plan")

    def test_todo_write_updates_the_checklist(self):
        todos = [{"content": "Read", "status": "completed"}, {"content": "Fix", "status": "in_progress"}]
        bot = self.make([answer(calls=[("todo_write", {"todos": todos})]), answer("ok")])
        bot.turn("go")
        self.assertEqual(bot.todos, todos)
        self.assertEqual(self.ui.items, todos)

    def test_esc_during_an_answer_interrupts_cleanly(self):
        bot = self.make([answer("partial answer that keeps going")], stop_after=1)
        with self.assertRaises(Interrupted):
            bot.turn("long")
        self.assertEqual(bot.messages[-1]["role"], "user")

    def test_state_round_trip(self):
        bot = self.make([answer("Hi.")])
        bot.turn("hello")
        copy = self.make([])
        copy.restore(json.loads(json.dumps(bot.state())))
        self.assertEqual(copy.messages, bot.messages)


class WorkflowTest(AgentTest):
    """Checks after code changes, retries, the explore helper, project notes and context clearing."""

    def setUp(self):
        super().setUp()
        (self.folder / "m.py").write_text("x = 1\n")

    def checks(self, bot):
        return [m["content"] for m in bot.messages if m["role"] == "user" and m["content"].startswith("Automatic check")]

    def test_finishing_after_a_code_edit_without_running_anything_is_sent_back(self):
        edit = ("edit_file", {"path": "m.py", "old_text": "x = 1", "new_text": "x = 2"})
        run = ("run_command", {"command": "Write-Output ok"})
        bot = self.make([answer(calls=[edit]), answer("Done."), answer(calls=[run]), answer("Checked.")], mode="bypass")
        self.assertEqual(bot.turn("Set x to 2"), "Checked.")
        self.assertEqual(len(self.checks(bot)), 1)
        self.assertIn("m.py", self.checks(bot)[0])
        self.assertTrue(bot.verified())

    def test_a_failed_check_is_sent_back_at_most_twice(self):
        edit = ("edit_file", {"path": "m.py", "old_text": "x = 1", "new_text": "x = 2"})
        fail = ("run_command", {"command": "exit 1"})
        bot = self.make([answer(calls=[edit]), answer(calls=[fail]), answer("Done."), answer("Unrelated."),
                         answer("Final.")], mode="bypass")
        self.assertEqual(bot.turn("Set x to 2"), "Final.")
        self.assertEqual(len(self.checks(bot)), 2)
        self.assertIn("failed", self.checks(bot)[0])
        self.assertFalse(bot.verified())

    def test_document_edits_need_no_check(self):
        edit = ("edit_file", {"path": "a.txt", "old_text": "hello", "new_text": "bye"})
        bot = self.make([answer(calls=[edit]), answer("Done.")], mode="bypass")
        self.assertEqual(bot.turn("Edit the text"), "Done.")
        self.assertEqual(self.checks(bot), [])

    def test_attempts_undo_a_failed_try_and_start_again(self):
        edit = ("edit_file", {"path": "m.py", "old_text": "x = 1", "new_text": "x = 2"})
        new = ("write_file", {"path": "new.py", "content": "y = 3"})
        fail = ("run_command", {"command": "exit 1"})
        ok = ("run_command", {"command": "Write-Output fine"})
        bot = self.make([answer(calls=[edit]), answer(calls=[new]), answer(calls=[fail]), answer("Done."),
                         answer("Done."), answer("Done."),            # first try: two checks, still failing
                         answer(calls=[ok]), answer("Nothing to change.")], mode="bypass", attempts=2)
        self.assertEqual(bot.ask("Fix it"), "Nothing to change.")
        self.assertEqual((self.folder / "m.py").read_text(), "x = 1\n")
        self.assertFalse((self.folder / "new.py").exists())
        self.assertEqual(bot.messages[0], {"role": "user", "content": "Fix it"})
        self.assertEqual(self.checks(bot), [])  # the first try's conversation is gone
        self.assertTrue(any(x[0] == "notice" and "Attempt 1 of 2" in x[1] for x in self.ui.log))

    def test_one_attempt_keeps_a_failed_try(self):
        edit = ("edit_file", {"path": "m.py", "old_text": "x = 1", "new_text": "x = 2"})
        bot = self.make([answer(calls=[edit]), answer("Done."), answer("Done."), answer("Done.")], mode="bypass")
        bot.ask("Fix it")
        self.assertEqual((self.folder / "m.py").read_text(), "x = 2\n")

    def test_explore_runs_a_helper_with_its_own_context(self):
        bot = self.make([answer(calls=[("explore", {"question": "What does a.txt say?"})]),
                         answer(calls=[("read_file", {"path": "a.txt"})]),     # the helper reads
                         answer("a.txt:1 says hello."),                          # and reports
                         answer("It says hello.")])
        self.assertEqual(bot.turn("Look into it"), "It says hello.")
        helper = self.server.bodies[1]
        self.assertIn("code-search helper", helper["messages"][0]["content"])
        self.assertEqual({t["function"]["name"] for t in helper["tools"]}, {"list_directory", "read_file", "search_files"})
        self.assertEqual(bot.messages[2]["content"], "a.txt:1 says hello.")
        self.assertFalse(any(m["role"] == "tool" and "1: hello" in m["content"] for m in bot.messages))

    def test_searching_for_a_file_path_explains_read_file(self):
        bot = self.make([answer(calls=[("search_files", {"query": "m.py"})]),
                         answer(calls=[("search_files", {"query": "x = 1"})]), answer("Found it.")])
        bot.turn("Find x")
        self.assertIn("is a file path", bot.messages[2]["content"])
        self.assertIn("m.py:1: x = 1", bot.messages[4]["content"])  # ordinary text searches still work

    def test_save_note_appends_and_notes_reach_the_prompt(self):
        note = ("save_note", {"note": "Run tests with py -m unittest"})
        bot = self.make([answer(calls=[note]), answer(calls=[note]), answer("Saved."), answer("Hi.")])
        bot.turn("Remember how to test")
        self.assertIn("already", bot.messages[4]["content"])
        notes = (self.folder / ".qwen" / "NOTES.md").read_text(encoding="utf-8")
        self.assertEqual(notes.count("Run tests with py -m unittest"), 1)
        bot.turn("hello")
        self.assertIn("Run tests with py -m unittest", self.server.bodies[-1]["messages"][0]["content"])

    def test_finishing_a_step_clears_old_tool_output_in_long_sessions(self):
        (self.folder / "big.txt").write_text("\n".join(f"line {i} of a long file" for i in range(60)))
        reads = [answer(calls=[("read_file", {"path": "big.txt", "start_line": i + 1})], prompt_tokens=20000)
                 for i in range(8)]
        done = [{"content": "Read everything", "status": "completed"}, {"content": "Fix", "status": "in_progress"}]
        bot = self.make([*reads, answer(calls=[("todo_write", {"todos": done})], prompt_tokens=20000),
                         answer("ok", prompt_tokens=20000)])
        bot.turn("Read it all")
        reads = [m["content"] for m in bot.messages if m["role"] == "tool" and m["name"] == "read_file"]
        cleared = len(reads) - agent.KEEP_RESULTS  # the 6 latest results at the time the step finished stay
        self.assertTrue(all(r.startswith(agent.CLEARED) for r in reads[:cleared]))
        self.assertFalse(any(r.startswith(agent.CLEARED) for r in reads[cleared:]))
        self.assertGreater(cleared, 0)


class CommandTest(unittest.TestCase):
    def test_output_and_exit_code(self):
        out = run_command(tempfile.gettempdir(), "Write-Output 'zdravo čšž'; exit 3")
        self.assertIn("zdravo čšž", out)
        self.assertTrue(out.endswith("[exit code 3]"))

    def test_timeout_stops_the_command(self):
        start = time.monotonic()
        out = run_command(tempfile.gettempdir(), "Start-Sleep 30", timeout=1)
        self.assertLess(time.monotonic() - start, 10)
        self.assertIn("timed out after 1 s", out)

    def test_other_virtual_environments_are_left_out(self):
        root = Path(tempfile.mkdtemp())
        other, own = root / "other" / "venv", root / "project" / ".venv"
        for venv in (other, own):
            (venv / "Scripts").mkdir(parents=True)
            (venv / "pyvenv.cfg").write_text("home = x\n")
        path = os.pathsep.join([str(other / "Scripts"), str(own / "Scripts"), r"C:\Windows"])
        with unittest.mock.patch.dict(os.environ, {"PATH": path, "VIRTUAL_ENV": str(other)}):
            env = agent.command_env(root / "project")
        entries = env["PATH"].split(os.pathsep)
        self.assertNotIn(str(other / "Scripts"), entries)
        self.assertIn(str(own / "Scripts"), entries)
        self.assertIn(r"C:\Windows", entries)
        self.assertNotIn("VIRTUAL_ENV", env)
        self.assertEqual(entries[:len(agent.main_python())], agent.main_python())

    def test_python_is_the_main_python(self):
        out = run_command(tempfile.mkdtemp(), "python -c 'import sys; print(sys.prefix)'; pip --version")
        self.assertTrue(out.endswith("[exit code 0]"), out)
        self.assertNotIn("hermes", out.lower())
        self.assertEqual(out.lower().count(Path(agent.main_python()[0]).name.lower()), 2, out)

    def test_long_output_is_capped(self):
        out = run_command(tempfile.gettempdir(), "1..20000 | % { 'line ' + $_ }")
        self.assertIn("characters omitted", out)
        self.assertIn("line 20000", out)
        self.assertLess(len(out), agent.HEAD + agent.TAIL + 200)


if __name__ == "__main__":
    unittest.main()
