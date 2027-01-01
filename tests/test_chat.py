"""Unit tests for the chat mode: tool-call parsing, the confirmation path, the allowlist."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from deskhand import chat, config as config_mod, fileops, safety

from fake_llm_server import say, tool_call


def make_cfg(tmp: Path, roots, **extra):
    data = {
        "allowed_roots": [str(r) for r in roots],
        "log_path": str(tmp / "operations.log"),
        "profile_path": str(tmp / "profile.json"),
        "applications_dir": str(tmp / "applications"),
    }
    data.update(extra)
    return config_mod.Config(data, tmp / "config.json")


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


class DummyLLM:
    base_url = "http://localhost:11434/v1"
    model = "test-model"
    timeout = 30

    def chat(self, *args, **kwargs):
        raise AssertionError("this test should not call the model")


# ---------------------------------------------------------------------------
# parsing
# ---------------------------------------------------------------------------

class ParseToolCallsTests(unittest.TestCase):
    def test_reads_a_standard_tool_call(self):
        calls = chat.parse_tool_calls(
            tool_call("files_summary", {"path": "~/Documents"})
        )
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].name, "files_summary")
        self.assertEqual(calls[0].arguments, {"path": "~/Documents"})
        self.assertIsNone(calls[0].error)

    def test_arguments_already_an_object(self):
        message = {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "files_dups", "arguments": {"path": "/tmp"}}}
            ],
        }
        calls = chat.parse_tool_calls(message)
        self.assertEqual(calls[0].arguments, {"path": "/tmp"})
        self.assertIsNone(calls[0].error)

    def test_empty_arguments_are_allowed(self):
        message = {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "c1", "function": {"name": "files_summary", "arguments": ""}}],
        }
        calls = chat.parse_tool_calls(message)
        self.assertEqual(calls[0].arguments, {})
        self.assertIsNone(calls[0].error)

    def test_broken_arguments_are_reported_not_run(self):
        message = {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "c1", "function": {"name": "files_move", "arguments": "{path: broken"}}],
        }
        calls = chat.parse_tool_calls(message)
        self.assertEqual(calls[0].arguments, {})
        self.assertIn("not valid JSON", calls[0].error)

    def test_missing_name_is_reported(self):
        message = {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "c1", "function": {"arguments": "{}"}}],
        }
        calls = chat.parse_tool_calls(message)
        self.assertEqual(calls[0].name, "")
        self.assertIn("did not say which one", calls[0].error)

    def test_plain_reply_has_no_calls(self):
        self.assertEqual(chat.parse_tool_calls(say("Your Documents folder holds 12 files.")), [])

    def test_json_in_content_is_understood(self):
        message = say(
            "```json\n"
            '{"name": "files_search", "arguments": {"path": "~/Downloads", "ext": "pdf"}}\n'
            "```"
        )
        calls = chat.parse_tool_calls(message)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].name, "files_search")
        self.assertEqual(calls[0].arguments, {"path": "~/Downloads", "ext": "pdf"})
        self.assertEqual(calls[0].source, "content")

    def test_parameters_is_accepted_as_a_name_for_arguments(self):
        message = say('{"tool": "files_dups", "parameters": {"path": "/tmp"}}')
        calls = chat.parse_tool_calls(message)
        self.assertEqual(calls[0].name, "files_dups")
        self.assertEqual(calls[0].arguments, {"path": "/tmp"})

    def test_json_without_a_tool_name_is_not_a_call(self):
        self.assertEqual(chat.parse_tool_calls(say('{"files": 12}')), [])

    def test_broken_json_in_content_is_not_a_call(self):
        self.assertEqual(chat.parse_tool_calls(say('{"name": "files_summary", ')), [])


# ---------------------------------------------------------------------------
# the tools that exist
# ---------------------------------------------------------------------------

class RegistryTests(unittest.TestCase):
    def test_tools_are_exactly_the_existing_capabilities(self):
        self.assertEqual(
            sorted(chat.tool_names()),
            sorted([
                "files_summary", "files_search", "files_dups",
                "files_organize", "files_rename", "files_move",
                "jobs_prepare",
            ]),
        )
        self.assertEqual(sorted(chat.TOOLS), sorted(chat.tool_names()))

    def test_no_tool_submits_or_stores_a_password(self):
        for name in chat.tool_names():
            lowered = name.lower()
            for forbidden in ("submit", "send", "apply_now", "login", "password", "credential"):
                self.assertNotIn(forbidden, lowered)
        prompt = chat.system_prompt(make_cfg(Path("/tmp"), [Path("/tmp")]))
        self.assertIn("never submit", prompt)
        self.assertIn("password", prompt)

    def test_every_schema_is_wellformed(self):
        for schema in chat.tool_schemas():
            self.assertEqual(schema["type"], "function")
            function = schema["function"]
            self.assertTrue(function["name"])
            self.assertGreater(len(function["description"]), 20)
            self.assertEqual(function["parameters"]["type"], "object")
            for required in function["parameters"]["required"]:
                self.assertIn(required, function["parameters"]["properties"])


# ---------------------------------------------------------------------------
# the confirmation path
# ---------------------------------------------------------------------------

class ConfirmationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.root = self.base / "allowed"
        self.root.mkdir()
        (self.root / "report.txt").write_text("hello")
        (self.root / "notes.md").write_text("notes")
        self.cfg = make_cfg(self.base, [self.root])

    def tearDown(self):
        self.tmp.cleanup()

    def reset_folder(self):
        import shutil

        for child in self.root.iterdir():
            if child.is_dir():
                shutil.rmtree(child)
            else:
                child.unlink()
        (self.root / "report.txt").write_text("hello")
        (self.root / "notes.md").write_text("notes")

    def session(self, answers=None, **kwargs):
        recorder = Recorder(answers)
        session = chat.Session(
            self.cfg, DummyLLM(), input_fn=recorder.ask, output_fn=recorder.show, **kwargs
        )
        return session, recorder

    def test_declining_changes_nothing(self):
        session, recorder = self.session(answers=["n"])
        plan = fileops.plan_organize(self.root, by="type")
        result = session.apply_plan(plan, "organize", "Move these?")
        self.assertFalse(result.ok)
        self.assertFalse(result.changed)
        self.assertTrue((self.root / "report.txt").exists())
        self.assertFalse((self.root / "txt").exists())
        self.assertEqual(len(recorder.confirmations), 1)
        self.assertIn("report.txt ->", recorder.text)
        self.assertIn("nothing was changed", result.text)

    def test_yes_applies_the_plan(self):
        session, recorder = self.session(answers=["y"])
        plan = fileops.plan_organize(self.root, by="type")
        result = session.apply_plan(plan, "organize", "Move these?")
        self.assertTrue(result.ok)
        self.assertTrue(result.changed)
        self.assertTrue((self.root / "txt" / "report.txt").exists())
        self.assertFalse((self.root / "report.txt").exists())
        self.assertEqual(len(recorder.confirmations), 1)

    def test_yes_word_variants(self):
        for answer in ("y", "Y", "yes", "YES", " y "):
            with self.subTest(answer=answer):
                self.reset_folder()
                session, _ = self.session(answers=[answer])
                plan = fileops.plan_organize(self.root, by="type")
                self.assertTrue(session.apply_plan(plan, "organize", "Move these?").changed)

    def test_anything_else_is_a_no(self):
        for answer in ("", "n", "no", "sure", "ok", "yess"):
            with self.subTest(answer=answer):
                self.reset_folder()
                session, _ = self.session(answers=[answer])
                plan = fileops.plan_organize(self.root, by="type")
                self.assertFalse(session.apply_plan(plan, "organize", "Move these?").changed)

    def test_dry_run_shows_the_plan_and_changes_nothing(self):
        session, recorder = self.session(answers=[], dry_run=True)
        plan = fileops.plan_organize(self.root, by="type")
        result = session.apply_plan(plan, "organize", "Move these?")
        self.assertFalse(result.changed)
        self.assertTrue((self.root / "report.txt").exists())
        self.assertEqual(recorder.confirmations, [])
        self.assertIn("dry run", recorder.text)

    def test_assume_yes_does_not_ask(self):
        session, recorder = self.session(answers=[], assume_yes=True)
        plan = fileops.plan_organize(self.root, by="type")
        result = session.apply_plan(plan, "organize", "Move these?")
        self.assertTrue(result.changed)
        self.assertEqual(recorder.confirmations, [])
        self.assertIn("yes (--yes)", recorder.text)

    def test_a_plan_with_nothing_to_do_never_asks(self):
        (self.root / "txt").mkdir()
        (self.root / "report.txt").rename(self.root / "txt" / "report.txt")
        (self.root / "notes.md").unlink()
        session, recorder = self.session(answers=[])
        plan = fileops.plan_organize(self.root, by="type")
        result = session.apply_plan(plan, "organize", "Move these?")
        self.assertEqual(plan, [])
        self.assertFalse(result.changed)
        self.assertEqual(recorder.confirmations, [])

    def test_eof_at_the_question_is_a_no(self):
        session, _ = self.session(answers=[])
        plan = fileops.plan_organize(self.root, by="type")
        result = session.apply_plan(plan, "organize", "Move these?")
        self.assertFalse(result.changed)
        self.assertTrue((self.root / "report.txt").exists())

    def test_every_change_is_logged(self):
        session, _ = self.session(answers=["y"])
        plan = fileops.plan_organize(self.root, by="type")
        session.apply_plan(plan, "organize", "Move these?")
        log = Path(self.cfg.log_path).read_text().strip().splitlines()
        self.assertEqual(len(log), 2)
        entry = json.loads(log[0])
        self.assertEqual(entry["action"], "organize")
        self.assertEqual(entry["result"], "done")


# ---------------------------------------------------------------------------
# the allowlist
# ---------------------------------------------------------------------------

class RefusalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.root = self.base / "allowed"
        self.root.mkdir()
        self.outside = self.base / "outside"
        self.outside.mkdir()
        (self.outside / "secret.txt").write_text("private")
        self.cfg = make_cfg(self.base, [self.root])
        self.recorder = Recorder(answers=[])
        self.session = chat.Session(
            self.cfg, DummyLLM(), input_fn=self.recorder.ask, output_fn=self.recorder.show
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_path_outside_the_allowlist_is_refused_without_asking(self):
        call = chat.ToolCall(name="files_summary", arguments={"path": str(self.outside)})
        result = self.session.run_call(call)
        self.assertFalse(result.ok)
        self.assertIn("refused", result.text)
        self.assertIn("outside the folders", result.text)
        self.assertEqual(self.recorder.confirmations, [])
        self.assertEqual(self.session.asked, 0)

    def test_a_write_outside_the_allowlist_is_refused_without_asking(self):
        call = chat.ToolCall(
            name="files_move",
            arguments={"source": str(self.outside / "secret.txt"), "destination": str(self.root)},
        )
        result = self.session.run_call(call)
        self.assertFalse(result.ok)
        self.assertTrue((self.outside / "secret.txt").exists())
        self.assertEqual(self.recorder.confirmations, [])
        self.assertEqual(self.session.asked, 0)

    def test_a_system_path_is_refused(self):
        call = chat.ToolCall(name="files_summary", arguments={"path": "/etc"})
        result = self.session.run_call(call)
        self.assertFalse(result.ok)
        self.assertIn("refused", result.text)

    def test_an_unknown_tool_is_refused_and_the_list_is_given(self):
        result = self.session.run_call(chat.ToolCall(name="delete_everything", arguments={}))
        self.assertFalse(result.ok)
        self.assertIn("no tool called delete_everything", result.text)
        self.assertIn("files_move", result.text)

    def test_a_missing_argument_is_reported(self):
        result = self.session.run_call(chat.ToolCall(name="files_summary", arguments={}))
        self.assertFalse(result.ok)
        self.assertIn("path argument is missing", result.text)


# ---------------------------------------------------------------------------
# endpoint choice
# ---------------------------------------------------------------------------

class EndpointTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        patcher = mock.patch.dict(os.environ, {}, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        for key in ("DESKHAND_BASE_URL", "DESKHAND_MODEL", "DESKHAND_API_KEY"):
            os.environ.pop(key, None)

    def tearDown(self):
        self.tmp.cleanup()

    def test_nothing_set_means_ollama_on_this_machine(self):
        cfg = make_cfg(self.base, [self.base])
        base, model = chat.resolve_endpoint(cfg)
        self.assertEqual(base, "http://localhost:11434/v1")
        self.assertEqual(model, chat.OLLAMA_MODEL)

    def test_a_key_alone_keeps_the_openai_default(self):
        os.environ["DESKHAND_API_KEY"] = "sk-test"
        cfg = make_cfg(self.base, [self.base])
        base, model = chat.resolve_endpoint(cfg)
        self.assertEqual(base, "https://api.openai.com/v1")
        self.assertEqual(model, "gpt-4o-mini")

    def test_the_environment_base_url_wins(self):
        os.environ["DESKHAND_BASE_URL"] = "http://127.0.0.1:11434/v1"
        cfg = make_cfg(self.base, [self.base])
        base, model = chat.resolve_endpoint(cfg)
        self.assertEqual(base, "http://127.0.0.1:11434/v1")
        self.assertEqual(model, chat.OLLAMA_MODEL)

    def test_a_base_url_in_the_config_file_is_used(self):
        cfg = make_cfg(self.base, [self.base], model={"base_url": "http://localhost:11434/v1"})
        self.assertEqual(chat.resolve_endpoint(cfg)[0], "http://localhost:11434/v1")

    def test_a_remote_endpoint_without_a_key_is_not_available(self):
        from deskhand.llm import LLM

        self.assertFalse(LLM("", "https://api.openai.com/v1", "gpt-4o-mini").available)
        self.assertTrue(LLM("", "http://localhost:11434/v1", "llama3.1:8b").available)

    def test_a_local_endpoint_sends_no_authorization_header(self):
        from deskhand.llm import LLM

        self.assertEqual(LLM("", "http://localhost:11434/v1", "m")._headers(), {"Content-Type": "application/json"})
        self.assertIn("Authorization", LLM("sk-1", "https://api.openai.com/v1", "m")._headers())


# ---------------------------------------------------------------------------
# jobs prepare keeps its limits
# ---------------------------------------------------------------------------

class JobsPrepareTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cfg = make_cfg(self.base, [self.base])

    def tearDown(self):
        self.tmp.cleanup()

    def test_dry_run_writes_nothing(self):
        recorder = Recorder(answers=[])
        session = chat.Session(
            self.cfg, DummyLLM(), input_fn=recorder.ask, output_fn=recorder.show, dry_run=True
        )
        result = session.run_call(
            chat.ToolCall(name="jobs_prepare", arguments={"url": "https://example.org/job"})
        )
        self.assertTrue(result.ok)
        self.assertFalse(result.changed)
        self.assertIn("dry run", result.text)
        self.assertFalse((self.base / "applications").exists())
        self.assertEqual(recorder.confirmations, [])

    def test_declining_writes_nothing(self):
        recorder = Recorder(answers=["n"])
        session = chat.Session(self.cfg, DummyLLM(), input_fn=recorder.ask, output_fn=recorder.show)
        result = session.run_call(
            chat.ToolCall(name="jobs_prepare", arguments={"url": "https://example.org/job"})
        )
        self.assertFalse(result.ok)
        self.assertFalse((self.base / "applications").exists())
        self.assertEqual(len(recorder.confirmations), 1)

    def test_a_posting_text_file_outside_the_allowlist_is_refused(self):
        outside = self.base.parent / "elsewhere.txt"
        recorder = Recorder(answers=["y"])
        session = chat.Session(self.cfg, DummyLLM(), input_fn=recorder.ask, output_fn=recorder.show)
        result = session.run_call(
            chat.ToolCall(name="jobs_prepare", arguments={"url": "u", "posting_text": str(outside)})
        )
        self.assertFalse(result.ok)
        self.assertIn("refused", result.text)


if __name__ == "__main__":
    unittest.main()
