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
from agent import STEER_NOTE, Agent, Interrupted, UI, run_command
from engine_core import DEFAULTS, count_tokens, fit_tokens
from permissions import Permissions
from project import run_tool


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
                if isinstance(events, str):      # an error reply, like llama-server's context overflow
                    self.send_response(400)
                    self.end_headers()
                    self.wfile.write(events.encode())
                    return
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

    def test_searching_for_a_file_path_explains_read_file(self):
        bot = self.make([answer(calls=[("search_files", {"query": "a.txt"})]),
                         answer(calls=[("search_files", {"query": "hello"})]), answer("Found it.")])
        bot.turn("Find hello")
        self.assertIn("is a file path", bot.messages[2]["content"])
        self.assertIn("a.txt:1: hello", bot.messages[4]["content"])  # ordinary text searches still work

    def test_state_round_trip(self):
        bot = self.make([answer("Hi.")])
        bot.turn("hello")
        copy = self.make([])
        copy.restore(json.loads(json.dumps(bot.state())))
        self.assertEqual(copy.messages, bot.messages)


class SteerTest(AgentTest):
    """A message sent while the model works joins the task instead of waiting for it to finish."""

    def test_a_message_while_writing_pauses_the_answer_and_is_read_next(self):
        bot = self.make([answer("I will rewrite the whole project in Rust, starting with"), answer("OK, staying in Python.")])
        sent = []

        def tick():
            if self.ui.text and not sent:       # once it has started writing
                sent.append(True)
                bot.steer("no, keep it in Python")
        self.ui.tick = tick
        self.assertEqual(bot.turn("Fix the bug"), "OK, staying in Python.")
        roles = [m["role"] for m in bot.messages]
        self.assertEqual(roles, ["user", "assistant", "user", "assistant"])
        self.assertIn("[paused: the user added a message]", bot.messages[1]["content"])
        self.assertTrue(bot.messages[1]["content"].startswith("I will"))
        self.assertEqual(bot.messages[2]["content"], STEER_NOTE + "\nno, keep it in Python")
        self.assertEqual(self.server.bodies[1]["messages"][-1]["content"], bot.messages[2]["content"])

    def test_a_message_while_a_tool_runs_waits_for_the_tool(self):
        bot = self.make([answer(calls=[("read_file", {"path": "a.txt"})]), answer("Done, with your hint.")])
        finished = self.ui.tool_finished

        def tool_finished(name, args, result, ok):
            finished(name, args, result, ok)
            bot.steer("the bug is in b.txt")      # not writing now: nothing is cut short
        self.ui.tool_finished = tool_finished
        self.assertEqual(bot.turn("Look into it"), "Done, with your hint.")
        self.assertIn("1: hello", bot.messages[2]["content"])          # the tool's result arrived whole
        self.assertEqual(bot.messages[3]["role"], "user")
        self.assertIn("the bug is in b.txt", bot.messages[3]["content"])
        self.assertEqual(len(self.server.bodies), 2)

    def test_a_message_as_the_answer_ends_is_answered_too(self):
        bot = self.make([answer("All done."), answer("Yes, I also checked b.txt.")])
        done = []

        def answer_done(content):
            if not done:
                done.append(content)
                bot.inbox.append("did you check b.txt?")
        self.ui.answer_done = answer_done
        self.assertEqual(bot.turn("Do it"), "Yes, I also checked b.txt.")
        self.assertEqual([m["role"] for m in bot.messages], ["user", "assistant", "user", "assistant"])

    def test_compaction_is_not_cut_short(self):
        bot = self.make([answer("Summary.")])
        bot.messages = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}]
        self.ui.tick = lambda: bot.inbox or bot.steer("later")
        bot.compact()
        self.assertEqual(bot.summary, "Summary.")
        self.assertEqual(bot.inbox, ["later"])


class ContextTest(AgentTest):
    """Long tool output and a full context: nothing may send a request bigger than the context."""
    OVERFLOW = ('{"error":{"code":400,"message":"request (126692 tokens) exceeds the available context size '
                '(98304 tokens), try increasing it","type":"exceed_context_size_error"}}')

    def run_big(self, output, script, prompt_tokens=100, **settings):
        command = ("run_command", {"command": "dump"})
        bot = self.make([answer(calls=[command], prompt_tokens=prompt_tokens), *script], answers=["yes"], **settings)
        with unittest.mock.patch.object(agent, "run_command", return_value=output + "\n[exit code 0]"):
            bot.turn("Find seed 4242 in the dump")
        return bot

    def test_token_count_is_cautious_for_dense_json(self):
        self.assertGreaterEqual(count_tokens(json.dumps({"seeds": list(range(100000, 120000))})), 120000)
        self.assertLess(count_tokens("The quick brown fox jumps over the lazy dog. " * 100), 1500)

    def test_fit_and_split_keep_within_their_limits(self):
        text = "\n".join(json.dumps({"seed": i, "hash": f"{i * 7919:x}"}) for i in range(5000))
        cut = fit_tokens(text, 2000, "hint")
        self.assertLessEqual(count_tokens(cut), 2100)
        self.assertTrue(cut.startswith(text[:100]) and cut.endswith(text[-100:]) and "hint" in cut)
        parts = agent.split_tokens(text, 3)
        self.assertEqual("".join(parts), text)
        self.assertEqual(len(parts), 3)
        sizes = [count_tokens(p) for p in parts]
        self.assertLess(max(sizes) - min(sizes), max(sizes) // 5)

    def test_long_output_is_saved_and_summarized_in_parts(self):
        dump = "\n".join(json.dumps({"seed": i, "crash": round(i * 1.37, 2)}) for i in range(3000))
        parts = -(-count_tokens(dump + "\n[exit code 0]") // agent.DIGEST_PART)
        self.assertGreaterEqual(parts, 2)
        notes = [answer("Seeds 0-1499; seed 4242 crashed at 5810.54.")] + [answer("More seeds.")] * (parts - 1)
        bot = self.run_big(dump, [*notes, answer("Seed 4242 crashed at 5810.54.")])
        reply = bot.messages[2]["content"]
        self.assertIn("seed 4242 crashed at 5810.54", reply)
        self.assertLess(count_tokens(reply), 1000)
        saved = next((self.folder / ".qwen-local" / "outputs").glob("*-run_command.txt"))
        self.assertEqual(saved.read_text(encoding="utf-8"), dump + "\n[exit code 0]")
        self.assertIn(saved.relative_to(self.folder).as_posix(), reply)
        self.assertEqual((self.folder / ".qwen-local" / ".gitignore").read_text(), "*\n")
        rel = saved.relative_to(self.folder).as_posix()        # the model can search the one file for details
        self.assertIn(f'{Path(rel)}:2425: {{"seed": 2424', run_tool(self.folder, "search_files",
                                                               {"path": rel, "query": '"seed": 2424,'}))
        side = self.server.bodies[1:1 + parts]
        self.assertTrue(all("tools" not in b and "long tool output" in b["messages"][0]["content"] for b in side))
        self.assertIn("Find seed 4242", side[0]["messages"][1]["content"])   # it summarizes for the task
        self.assertIn(f"part 2 of {parts}", side[1]["messages"][1]["content"])
        self.assertTrue(all(count_tokens(b["messages"]) < DEFAULTS["context"] - 4000 for b in side))
        self.assertTrue(any(x[0] == "notice" and f"summarizing it in {parts} parts" in x[1] for x in self.ui.log))

    def test_a_half_full_conversation_is_compacted_before_summarizing(self):
        dump = "7" * 20000
        bot = self.run_big(dump, [answer("## Notes\nuser wants seed 4242"), answer("Digits only."),
                                  answer("Done.")], prompt_tokens=60000)
        self.assertEqual(self.server.bodies[1]["messages"][-1]["content"], agent.COMPACT_PROMPT)
        self.assertIn("seed 4242", bot.summary)
        self.assertEqual([m["role"] for m in bot.messages], ["user", "assistant", "tool", "assistant"])
        self.assertEqual(bot.messages[0]["content"], agent.CONTINUE)
        self.assertEqual(bot.messages[1]["tool_calls"][0]["id"], bot.messages[2]["tool_call_id"])
        self.assertIn("user wants seed 4242", self.server.bodies[3]["messages"][0]["content"])

    def test_one_line_json_is_saved_readable_and_long_lines_are_searchable(self):
        bot = self.make([])
        flat = json.dumps(json.dumps([{"seed": i, "hash": f"{i * 7919:08x}"} for i in range(3000)]))
        rel = bot.save_output("browser_devtools", flat)
        self.assertGreater(len((self.folder / rel).read_text(encoding="utf-8").splitlines()), 3000)
        (self.folder / "min.js").write_text("x=1;" * 5000 + "needle()" + ";y=2" * 5000)
        hit = run_tool(self.folder, "search_files", {"path": "min.js", "query": "needle"})
        self.assertIn("needle()", hit)
        self.assertLess(len(hit), 500)

    def test_long_file_reads_are_cut_not_summarized(self):
        (self.folder / "big.json").write_text("\n".join(str(i) * 3 for i in range(10000)))
        bot = self.make([answer(calls=[("read_file", {"path": "big.json"})]), answer("OK.")])
        bot.turn("Read it")
        self.assertLessEqual(count_tokens(bot.messages[2]["content"]), agent.DIGEST_AT + 100)
        self.assertIn("start_line", bot.messages[2]["content"])
        self.assertEqual(len(self.server.bodies), 2)

    def test_size_is_checked_before_every_request(self):
        dump = "word " * 7000             # under the summarizing size, but it tips a nearly full context over
        bot = self.run_big(dump, [answer("## Notes\nsummary"), answer("Done.")], prompt_tokens=75000)
        self.assertNotIn("tools", self.server.bodies[1])
        self.assertEqual(self.server.bodies[1]["messages"][-1]["content"], agent.COMPACT_PROMPT)
        self.assertEqual(bot.messages[0]["content"], agent.CONTINUE)

    def test_compaction_fits_however_big_the_conversation(self):
        bot = self.make([answer("Summary.")], context=16384)
        huge = "\n".join(str(i) for i in range(60000))
        bot.messages = [{"role": "user", "content": "go"},
                        {"role": "assistant", "content": "", "tool_calls": [{"id": "c0", "type": "function",
                         "function": {"name": "write_file", "arguments": json.dumps({"path": "x", "content": huge})}}]},
                        {"role": "tool", "tool_call_id": "c0", "name": "write_file", "content": huge},
                        {"role": "user", "content": "and then?"}]
        bot.compact()
        sent = self.server.bodies[0]
        self.assertLessEqual(count_tokens(sent["messages"]), 16384 - agent.COMPACT_REPLY)
        json.loads(sent["messages"][2]["tool_calls"][0]["function"]["arguments"])   # still valid JSON
        self.assertEqual(bot.summary, "Summary.")

    def test_an_overflow_error_compacts_and_retries_once(self):
        bot = self.make([answer(calls=[("list_directory", {"path": "."})]), self.OVERFLOW, answer("## Notes"),
                         answer("Done.")])
        self.assertEqual(bot.turn("List it"), "Done.")
        self.assertEqual(self.server.bodies[2]["messages"][-1]["content"], agent.COMPACT_PROMPT)
        self.assertTrue(any(x[0] == "notice" and "too big" in x[1] for x in self.ui.log))

    def test_an_old_session_is_estimated_in_full(self):
        bot = self.make([answer("## Notes"), answer("Hi.")])
        bot.restore({"messages": [{"role": "user", "content": "dump"},
                                  {"role": "assistant", "content": "7" * 90000}], "context_tokens": 50000})
        bot.turn("next")                 # the saved 50,000 tokens did not count the dump: it is estimated anew
        self.assertEqual(self.server.bodies[0]["messages"][-1]["content"], agent.COMPACT_PROMPT)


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
