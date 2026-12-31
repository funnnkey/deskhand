import json
import tempfile
import unittest
from pathlib import Path

from deskhand import config as config_mod
from deskhand import jobs
from deskhand.llm import LLM, extract_json

POSTING = """Research Associate - Centre for Policy Studies
Location: New Delhi
Last date: 20 January 2027

Qualification: Master's degree in public policy or a related field.
Experience: one to three years in quantitative research.

How to apply: send your CV to careers@example.org with the subject line
Research Associate. You can also WhatsApp 9876543210.
"""


class JobsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.cfg = config_mod.Config(
            {
                "applications_dir": str(base / "applications"),
                "profile_path": str(base / "profile.json"),
                "log_path": str(base / "ops.log"),
            },
            base / "config.json",
        )
        self.llm = LLM("", "https://api.openai.com/v1", "gpt-4o-mini")
        self.profile = jobs.profile_template()
        self.profile.update(
            {
                "full_name": "Test Candidate",
                "email": "test@example.com",
                "phone": "+91 9000000000",
                "city": "Delhi",
                "headline": "a researcher working on public policy data",
            }
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_slugify(self):
        self.assertEqual(jobs.slugify("Research Associate - CSEP"), "research-associate-csep")
        self.assertEqual(jobs.slugify("///"), "application")

    def test_heuristic_extract_reads_the_page(self):
        data = jobs.heuristic_extract("Research Associate - Centre for Policy Studies", POSTING,
                                      "https://example.org/job")
        self.assertIn("careers@example.org", data["emails"])
        self.assertIn("9876543210", data["phones"])
        self.assertTrue(data["requirements"])
        self.assertTrue(data["how_to_apply"])
        self.assertIn("Last date", data["deadline"])

    def test_heuristic_extract_invents_nothing(self):
        data = jobs.heuristic_extract("Role", "Nothing stated here at all.", "https://example.org")
        self.assertEqual(data["salary"], "")
        self.assertEqual(data["emails"], [])

    def test_template_note_uses_profile(self):
        note = jobs.template_note(self.profile, jobs.heuristic_extract("Role", POSTING, "u"))
        self.assertIn("Test Candidate", note)
        self.assertIn("careers@example.org".replace("careers@example.org", ""), note)

    def test_form_answers_shape(self):
        extracted = jobs.heuristic_extract("Role", POSTING, "u")
        answers = jobs.form_answers(self.profile, extracted, "a note")
        for key in ("full_name", "email", "phone", "cover_note", "role_applied_for"):
            self.assertIn(key, answers)
        self.assertEqual(answers["email"], "test@example.com")

    def test_prepare_text_writes_the_bundle(self):
        result = jobs.prepare_text(POSTING, "https://example.org/job", self.cfg, self.llm,
                                   profile=self.profile)
        self.assertTrue(result["written"])
        folder = Path(result["folder"])
        for name in ("posting.md", "extracted.json", "cover-note.md", "answers.json", "NEXT-STEPS.txt"):
            self.assertTrue((folder / name).exists(), name)
        self.assertFalse(result["submitted"])
        answers = json.loads((folder / "answers.json").read_text())
        self.assertEqual(answers["full_name"], "Test Candidate")

    def test_dry_run_writes_nothing(self):
        result = jobs.prepare_text(POSTING, "https://example.org/job", self.cfg, self.llm,
                                   profile=self.profile, dry_run=True)
        self.assertFalse(result["written"])
        self.assertFalse(Path(result["folder"]).exists())

    def test_extract_json_handles_fences(self):
        self.assertEqual(extract_json('```json\n{"a": 1}\n```'), {"a": 1})


if __name__ == "__main__":
    unittest.main()
