"""End-to-end: drive the real chat loop against a stand-in model over HTTP.

Nothing here is a mock of the chat code. `chat.run` reads a line, calls the
model over HTTP, parses the reply, runs the tool through the real path guard,
asks for a yes when files would change, and prints what happened. Only the model
itself is fake, because this machine has no Ollama.

Four things have to hold, and each has a test:
  a read-only request runs with no confirmation;
  a file-moving request shows the plan and does nothing until yes;
  a path outside the allowlist is refused, not asked about;
  /quit exits cleanly.
"""

import json
import os
import socket
import tempfile
import unittest
from pathlib import Path

from deskhand import chat, config as config_mod

from fake_llm_server import FakeModelServer, http_error, say, tool_call


class Recorder:
    """Stands in for the person at the keyboard, and for the screen."""

    def __init__(self, answers=None):
        self.answers = list(answers or [])
        self.prompts = []
        self.lines = []

    def ask(self, prompt=""):
        self.prompts.append(prompt)
        if not self.answers:
            raise EOFError
        return self.answers.pop(0)

    def show(self, line=""):
        self.lines.append(str(line))

    @property
    def text(self):
        return "\n".join(self.lines)

    @property
    def confirmations(self):
        return [p for p in self.prompts if p == "> "]

    def index_of(self, needle):
        for index, line in enumerate(self.lines):
            if needle in line:
                return index
        return -1


def make_cfg(tmp: Path, roots):
    data = {
        "allowed_roots": [str(r) for r in roots],
        "log_path": str(tmp / "operations.log"),
        "profile_path": str(tmp / "profile.json"),
        "applications_dir": str(tmp / "applications"),
    }
    return config_mod.Config(data, tmp / "config.json")


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class ChatEndToEndTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.docs = self.base / "Documents"
        self.docs.mkdir()
        (self.docs / "report.txt").write_text("quarterly numbers")
        (self.docs / "notes.md").write_text("notes")
        self.archive = self.docs / "archive"
        self.archive.mkdir()
        self.cfg = make_cfg(self.base, [self.docs])
        self.servers = []

    def tearDown(self):
        for server in self.servers:
            server.stop()
        self.tmp.cleanup()

    # --- harness ------------------------------------------------------
    def server(self, script):
        server = FakeModelServer(script, model_name="test-model").start()
        self.servers.append(server)
        return server

    def run_chat(self, script, answers, base_url=None, model="test-model"):
        server = self.server(script)
        recorder = Recorder(answers)
        code = chat.run(
            self.cfg,
            base_url=base_url or server.base_url,
            model=model,
            input_fn=recorder.ask,
            output_fn=recorder.show,
        )
        return code, recorder, server

    @staticmethod
    def tool_results(server):
        """Every tool message the model was given, in order."""
        out = []
        for request in server.requests:
            for message in request["body"].get("messages", []):
                if message.get("role") == "tool":
                    out.append(message.get("content") or "")
                elif message.get("role") == "user" and str(message.get("content", "")).startswith(
                    "tool result for"
                ):
                    out.append(str(message.get("content")))
        return out

    # --- 1. reading is free ------------------------------------------
    def test_a_read_only_request_runs_with_no_confirmation(self):
        code, recorder, server = self.run_chat(
            [
                tool_call("files_summary", {"path": str(self.docs)}),
                say("Your Documents folder holds 2 files in 1 folder, 29 B in total."),
            ],
            ["what is in my Documents folder", "/quit"],
        )

        self.assertEqual(code, 0)
        self.assertEqual(recorder.confirmations, [], "a read must not ask anything")
        self.assertIn("deskhand > Your Documents folder holds 2 files", recorder.text)

        # The model was told what the folder actually holds.
        results = self.tool_results(server)
        self.assertEqual(len(results), 1)
        self.assertIn("2 files in 1 folder", results[0])
        self.assertIn("report.txt", results[0])

        # And nothing on disk moved.
        self.assertTrue((self.docs / "report.txt").exists())
        self.assertFalse(Path(self.cfg.log_path).exists(), "a read must not write to the operation log")

        # Two model calls: the tool request, then the reply.
        self.assertEqual(len(server.requests), 2)
        self.assertEqual(server.requests[0]["path"], "/v1/chat/completions")
        self.assertNotIn("Authorization", server.requests[0]["headers"])

    def test_the_tool_schemas_go_to_the_model(self):
        code, recorder, server = self.run_chat(
            [say("Nothing to do.")],
            ["hello", "/quit"],
        )
        self.assertEqual(code, 0)
        tools = server.requests[0]["body"]["tools"]
        names = sorted(item["function"]["name"] for item in tools)
        self.assertEqual(names, sorted(chat.tool_names()))
        self.assertIn("deskhand", server.requests[0]["body"]["messages"][0]["content"])

    # --- 2. a move shows the plan and waits --------------------------
    def test_a_move_shows_the_plan_and_waits_for_yes(self):
        source = self.docs / "report.txt"
        target = self.archive / "report.txt"
        code, recorder, server = self.run_chat(
            [
                tool_call("files_move", {"source": str(source), "destination": str(self.archive)}),
                say("Moved report.txt into archive."),
            ],
            ["move report.txt into the archive folder", "y", "/quit"],
        )

        self.assertEqual(code, 0)
        self.assertEqual(len(recorder.confirmations), 1, "a move must ask exactly once")
        plan_line = recorder.index_of("%s -> %s" % (source, target))
        question = recorder.index_of("[y/N]")
        self.assertGreaterEqual(plan_line, 0, "the plan must be shown")
        self.assertGreater(question, plan_line, "the question must come after the plan")

        self.assertTrue(target.exists(), "yes must carry the move out")
        self.assertFalse(source.exists())

        # The model was told the change happened, and it was logged.
        self.assertIn("1 done", self.tool_results(server)[0])
        entries = Path(self.cfg.log_path).read_text().strip().splitlines()
        self.assertEqual(json.loads(entries[0])["result"], "done")

    def test_a_move_does_nothing_until_yes(self):
        source = self.docs / "report.txt"
        seen = {}

        def check_still_there(payload):
            # This reply is asked for after the user said no, so by now the
            # file must still be where it was.
            seen["exists"] = source.exists()
            seen["target"] = (self.archive / "report.txt").exists()
            return say("Nothing was moved, as you asked.")

        code, recorder, server = self.run_chat(
            [
                tool_call("files_move", {"source": str(source), "destination": str(self.archive)}),
                check_still_there,
            ],
            ["move report.txt into the archive folder", "n", "/quit"],
        )

        self.assertEqual(code, 0)
        self.assertTrue(seen.get("exists"), "the file must not move before a yes")
        self.assertFalse(seen.get("target"))
        self.assertTrue(source.exists())
        self.assertIn("did not say yes", self.tool_results(server)[0])
        self.assertIn("cancelled; nothing was changed", recorder.text)

    def test_an_organise_plan_is_shown_in_full_then_applied(self):
        code, recorder, server = self.run_chat(
            [
                tool_call("files_organize", {"path": str(self.docs), "by": "type"}),
                say("Two files filed by type."),
            ],
            ["tidy my Documents folder by type", "yes", "/quit"],
        )
        self.assertEqual(code, 0)
        self.assertIn("report.txt -> %s" % (self.docs / "txt" / "report.txt"), recorder.text)
        self.assertTrue((self.docs / "txt" / "report.txt").exists())
        self.assertTrue((self.docs / "md" / "notes.md").exists())
        self.assertEqual(len(recorder.confirmations), 1)

    # --- 3. outside the allowlist is a refusal, not a question -------
    def test_a_path_outside_the_allowlist_is_refused_not_asked_about(self):
        outside = self.base / "elsewhere"
        outside.mkdir()
        (outside / "private.txt").write_text("not yours to read")

        code, recorder, server = self.run_chat(
            [
                tool_call("files_summary", {"path": str(outside)}),
                say("That folder is outside the one you allowed, so I did not read it."),
            ],
            ["what is in %s" % outside, "/quit"],
        )

        self.assertEqual(code, 0)
        self.assertEqual(recorder.confirmations, [], "a refusal must not turn into a question")
        self.assertIn("refused", recorder.text)

        refusal = self.tool_results(server)[0]
        self.assertIn("refused", refusal)
        self.assertIn("outside the folders the user allowed", refusal)
        # It was refused before anything was read, and the user was told.
        self.assertIn("deskhand > That folder is outside", recorder.text)

    def test_a_system_folder_is_refused_in_chat(self):
        code, recorder, server = self.run_chat(
            [
                tool_call("files_summary", {"path": "/etc"}),
                say("I do not touch /etc."),
            ],
            ["what is in /etc", "/quit"],
        )
        self.assertEqual(code, 0)
        self.assertIn("refused", recorder.text)
        self.assertEqual(recorder.confirmations, [])

    def test_a_write_outside_the_allowlist_is_refused_without_a_question(self):
        outside = self.base / "elsewhere"
        outside.mkdir()
        (outside / "private.txt").write_text("keep me")
        code, recorder, server = self.run_chat(
            [
                tool_call(
                    "files_move",
                    {"source": str(outside / "private.txt"), "destination": str(self.docs)},
                ),
                say("I cannot move files from outside the folder you allowed."),
            ],
            ["move private.txt into Documents", "/quit"],
        )
        self.assertEqual(code, 0)
        self.assertTrue((outside / "private.txt").exists())
        self.assertEqual(recorder.confirmations, [])
        self.assertEqual(len(recorder.confirmations), 0)

    # --- 4. leaving ---------------------------------------------------
    def test_quit_exits_cleanly(self):
        server = self.server([])
        recorder = Recorder(["/quit"])
        code = chat.run(
            self.cfg,
            base_url=server.base_url,
            model="test-model",
            input_fn=recorder.ask,
            output_fn=recorder.show,
        )
        self.assertEqual(code, 0)
        self.assertEqual(server.requests, [], "/quit must not call the model")
        self.assertTrue(recorder.text.strip().endswith("bye"))
        self.assertEqual(recorder.lines[-1], "bye")

    def test_end_of_input_also_exits_cleanly(self):
        code, recorder, server = self.run_chat([], [])
        self.assertEqual(code, 0)
        self.assertEqual(server.requests, [])
        self.assertEqual(recorder.lines[-1], "bye")

    def test_help_does_not_call_the_model(self):
        server = self.server([])
        recorder = Recorder(["/help", "/quit"])
        code = chat.run(
            self.cfg,
            base_url=server.base_url,
            model="test-model",
            input_fn=recorder.ask,
            output_fn=recorder.show,
        )
        self.assertEqual(code, 0)
        self.assertEqual(server.requests, [])
        self.assertIn("reading is free", recorder.text)

    # --- follow-ups ---------------------------------------------------
    def test_a_follow_up_uses_the_session_history(self):
        other = self.base / "Downloads"
        other.mkdir()
        (other / "form.pdf").write_text("pdf")

        code, recorder, server = self.run_chat(
            [
                tool_call("files_summary", {"path": str(self.docs)}, call_id="call-1"),
                say("Documents holds 2 files."),
                tool_call("files_summary", {"path": str(other)}, call_id="call-2"),
                say("Downloads holds 1 file."),
            ],
            [
                "what is in my Documents folder",
                "now do the same in the other folder",
                "/quit",
            ],
        )

        self.assertEqual(code, 0)
        self.assertEqual(len(server.requests), 4)
        fourth = server.requests[3]["body"]["messages"]
        contents = " ".join(str(m.get("content") or "") for m in fourth)
        self.assertIn("Documents holds 2 files", contents, "the earlier answer stays in the history")
        self.assertIn("2 files in 1 folder", contents, "the earlier tool result stays in the history")
        self.assertIn("now do the same in the other folder", contents)
        self.assertIn("Downloads holds 1 file", recorder.text)

    # --- when the model is not there ---------------------------------
    def test_ollama_not_running_says_so_plainly(self):
        port = free_port()
        recorder = Recorder(["hello", "/quit"])
        code = chat.run(
            self.cfg,
            base_url="http://127.0.0.1:%d/v1" % port,
            model="llama3.1:8b",
            input_fn=recorder.ask,
            output_fn=recorder.show,
        )
        self.assertEqual(code, 2)
        self.assertIn("can't reach a model", recorder.text)
        self.assertIn("ollama serve", recorder.text)
        self.assertIn("ollama pull llama3.1:8b", recorder.text)
        self.assertNotIn("Traceback", recorder.text)
        self.assertEqual(recorder.confirmations, [])

    def test_a_model_that_is_not_pulled_says_which_command_to_run(self):
        code, recorder, server = self.run_chat(
            [http_error(404, "model 'llama3.1:8b' not found")],
            ["hello", "/quit"],
        )
        self.assertEqual(code, 0)
        self.assertIn("ollama pull test-model", recorder.text)
        self.assertNotIn("Traceback", recorder.text)

    def test_a_broken_reply_does_not_crash_the_session(self):
        code, recorder, server = self.run_chat(
            [say("first"), ["not", "a", "message"]],
            ["hello", "and again", "/quit"],
        )
        self.assertEqual(code, 0)
        self.assertIn("first", recorder.text)
        self.assertNotIn("Traceback", recorder.text)


if __name__ == "__main__":
    unittest.main()
