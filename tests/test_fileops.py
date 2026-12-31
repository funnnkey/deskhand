import tempfile
import unittest
from pathlib import Path

from deskhand import fileops
from deskhand.journal import Journal


class FileOpsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "invoice.pdf").write_bytes(b"x" * 100)
        (self.root / "notes.txt").write_text("the quick brown fox")
        (self.root / "photo.jpg").write_bytes(b"y" * 300)
        (self.root / "copy-of-invoice.pdf").write_bytes(b"x" * 100)
        sub = self.root / "projects"
        sub.mkdir()
        (sub / "readme.md").write_text("project notes and a shopping list")
        self.journal = Journal(self.root / "ops.log")

    def tearDown(self):
        self.tmp.cleanup()

    def test_list_dir_is_not_recursive_by_default(self):
        names = [e.name for e in fileops.list_dir(self.root)]
        self.assertIn("notes.txt", names)
        self.assertNotIn("readme.md", names)

    def test_recursive_list_reaches_subfolders(self):
        names = [e.name for e in fileops.list_dir(self.root, recursive=True)]
        self.assertIn("readme.md", names)

    def test_search_by_name(self):
        hits = fileops.search(self.root, name="*.pdf")
        self.assertEqual(len(hits), 2)

    def test_search_by_text(self):
        hits = fileops.search(self.root, text="brown fox")
        self.assertEqual([h.name for h in hits], ["notes.txt"])

    def test_search_by_extension_and_recursive(self):
        hits = fileops.search(self.root, suffix="md")
        self.assertEqual([h.name for h in hits], ["readme.md"])

    def test_find_duplicates_groups_identical_files(self):
        groups = fileops.find_duplicates(self.root)
        self.assertEqual(len(groups), 1)
        self.assertEqual({p.name for p in groups[0]}, {"invoice.pdf", "copy-of-invoice.pdf"})

    def test_summarize_counts_files_and_folders(self):
        data = fileops.summarize(self.root)
        self.assertEqual(data["file_count"], 5)
        self.assertEqual(data["dir_count"], 1)
        self.assertGreater(data["total_bytes"], 0)

    def test_organize_plan_and_apply(self):
        plan = fileops.plan_organize(self.root, by="type")
        self.assertTrue(plan)
        results = fileops.apply_moves(plan, journal=self.journal)
        self.assertTrue(all(r["result"] == "done" for r in results))
        self.assertTrue((self.root / "pdf" / "invoice.pdf").exists())
        self.assertTrue((self.root / "txt" / "notes.txt").exists())
        logged = self.journal.tail()
        self.assertEqual(len(logged), len(plan))
        self.assertEqual(logged[0]["action"], "move")

    def test_apply_moves_skips_when_target_exists(self):
        source = self.root / "notes.txt"
        target = self.root / "txt" / "notes.txt"
        target.parent.mkdir()
        target.write_text("already here")
        results = fileops.apply_moves([(source, target)])
        self.assertIn("target exists", results[0]["result"])
        self.assertTrue(source.exists())

    def test_dry_run_changes_nothing(self):
        plan = fileops.plan_organize(self.root, by="type")
        results = fileops.apply_moves(plan, journal=self.journal, dry_run=True)
        self.assertTrue(all(r["result"] == "planned" for r in results))
        self.assertTrue((self.root / "notes.txt").exists())
        self.assertEqual(self.journal.tail(), [])

    def test_rename_plan_uses_numbering(self):
        plan = fileops.plan_rename(self.root, pattern="{n}-{stem}")
        self.assertTrue(plan)
        self.assertTrue(plan[0][1].name[0].isdigit())

    def test_human_size(self):
        self.assertEqual(fileops.human_size(512), "512 B")
        self.assertEqual(fileops.human_size(2048), "2.0 KB")


if __name__ == "__main__":
    unittest.main()
