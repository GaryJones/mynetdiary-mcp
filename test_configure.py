"""Tests for configure.py's config merge. Run: python3 -m unittest -v test_configure"""

import json
import os
import tempfile
import unittest

import configure

ENTRY = configure.build_entry("a@example.test", "/tmp/downloads", "/usr/bin/python3")
OTHER = {"command": "node", "args": ["x.js"], "env": {"OTHER_PASSWORD": "keep-me"}}


class MergeConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "claude_desktop_config.json")

    def read(self):
        with open(self.path, encoding="utf-8") as handle:
            return json.load(handle)

    def backups(self):
        return [name for name in os.listdir(self.tmp.name) if ".bak-" in name]

    def test_creates_file_when_missing(self):
        self.assertEqual(configure.merge_config(self.path, ENTRY), "created")
        self.assertEqual(self.read(), {"mcpServers": {"mynetdiary": ENTRY}})
        self.assertEqual(self.backups(), [])

    def test_adds_entry_and_keeps_everything_else(self):
        before = {"preferences": {"x": 1}, "mcpServers": {"other": OTHER}}
        with open(self.path, "w", encoding="utf-8") as handle:
            json.dump(before, handle)
        os.chmod(self.path, 0o600)
        self.assertEqual(configure.merge_config(self.path, ENTRY), "added")
        after = self.read()
        self.assertEqual(after["preferences"], {"x": 1})
        self.assertEqual(after["mcpServers"]["other"], OTHER)
        self.assertEqual(after["mcpServers"]["mynetdiary"], ENTRY)
        self.assertEqual(list(after["mcpServers"]), ["other", "mynetdiary"])
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)
        self.assertEqual(len(self.backups()), 1)
        with open(os.path.join(self.tmp.name, self.backups()[0]), encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), before)

    def test_second_run_changes_nothing(self):
        configure.merge_config(self.path, ENTRY)
        self.assertEqual(configure.merge_config(self.path, ENTRY), "unchanged")
        self.assertEqual(self.backups(), [])

    def test_changed_entry_is_updated(self):
        configure.merge_config(self.path, ENTRY)
        new = configure.build_entry("b@example.test", "/tmp/downloads", "/usr/bin/python3")
        self.assertEqual(configure.merge_config(self.path, new), "updated")
        self.assertEqual(self.read()["mcpServers"]["mynetdiary"], new)

    def test_invalid_json_is_left_alone(self):
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write("{not json")
        with self.assertRaises(configure.SetupError):
            configure.merge_config(self.path, ENTRY)
        with open(self.path, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "{not json")
        self.assertEqual(os.listdir(self.tmp.name), ["claude_desktop_config.json"])

    def test_empty_file_is_treated_as_empty_config(self):
        open(self.path, "w").close()
        self.assertEqual(configure.merge_config(self.path, ENTRY), "added")
        self.assertEqual(self.read()["mcpServers"]["mynetdiary"], ENTRY)

    def test_missing_claude_folder_is_a_clear_error(self):
        with self.assertRaises(configure.SetupError) as caught:
            configure.merge_config(os.path.join(self.tmp.name, "nope", "c.json"), ENTRY)
        self.assertIn("claude.ai/download", str(caught.exception))

    def test_entry_points_at_server_next_to_configure(self):
        self.assertEqual(ENTRY["args"], [os.path.join(configure.HERE, "server.py")])
        self.assertTrue(os.path.isabs(ENTRY["args"][0]))

    def test_bad_email_is_rejected_before_anything_runs(self):
        with self.assertRaises(SystemExit):
            configure.main(["not-an-email"])


if __name__ == "__main__":
    unittest.main()
