"""Claude Code as editor or reviewer, with a stand-in program that is started like the real CLI."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from harness.app import create_demo
from harness.core import Halt, Manager, Problem, REVIEW_SCHEMA, Store, review_diff, validate_config

# Its output follows Claude Code 2.1: one JSON event per line, the last one of type "result".
FAKE = r'''
import json, os, sys
from pathlib import Path
args, prompt = sys.argv[1:], sys.stdin.buffer.read().decode("utf-8")
home = Path(__file__).parent
behavior = (home / "behavior").read_text()
with (home / "calls.jsonl").open("a", encoding="utf-8") as f:
    f.write(json.dumps({"args": args, "prompt": prompt, "cwd": os.getcwd()}) + "\n")
def finish(code=0, **data):
    print(json.dumps({"type": "result", "subtype": "success", "is_error": bool(code), **data}))
    raise SystemExit(code)
if args[:2] == ["auth", "status"]:
    print("someone@example.com")
    raise SystemExit(1 if behavior == "signed_out" else 0)
if behavior == "signed_out":
    finish(1, result="Not logged in - Please run /login")
if behavior == "old_version":
    print("error: unknown option '--restricted'", file=sys.stderr)
    raise SystemExit(1)
print(json.dumps({"type": "system", "subtype": "init"}))
if "--json-schema" in args:
    if behavior == "no_answer":
        finish(result="Looks fine")
    first = sum('"--json-schema"' in x for x in (home / "calls.jsonl").read_text(encoding="utf-8").splitlines()) == 1
    if behavior == "reject_once" and first:
        finish(result="", structured_output={"passed": False, "summary": "Needs work", "findings": ["Add an example"]})
    # Longer than one 16 KB read, so a runner that cuts lines would lose the answer.
    finish(result="x" * 60000, structured_output={"passed": True, "summary": "Reviewed", "findings": []})
Path("calculator.py").write_text('def add(a, b):\n    """Add two values."""\n    return a + b\n')
finish(result="done")
'''


class ClaudeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name) / "cli"
        self.home.mkdir()
        script = self.home / "fake.py"
        script.write_text(FAKE, encoding="utf-8")
        if os.name == "nt":  # npm installs the real one as a .cmd file too
            self.cli = self.home / "claude.cmd"
            self.cli.write_text(f'@"{sys.executable}" "{script}" %*\r\n')
        else:
            self.cli = self.home / "claude"
            self.cli.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n')
            self.cli.chmod(0o755)
        self.behave("pass")
        with patch("harness.core.shutil.which", return_value=None):
            self.manager = Manager(Store(Path(temp.name) / "data"), claude=str(self.cli))
        self.sample = create_demo(self.manager)

    def behave(self, name):
        (self.home / "behavior").write_text(name)

    def run_task(self):
        run = self.manager.start(self.sample["task"]["id"])
        self.manager.thread.join(60)
        self.assertFalse(self.manager.thread.is_alive())
        return self.manager.store.one("runs", run["id"])

    def calls(self):
        return [json.loads(x) for x in (self.home / "calls.jsonl").read_text(encoding="utf-8").splitlines()]

    def test_claude_edits_and_a_second_claude_reviews(self):
        run = self.run_task()
        self.assertEqual(run["status"], "verified", run["summary"])
        self.assertEqual(run["mode"], "claude/claude")
        edit, review = self.calls()
        for call in (edit, review):
            self.assertEqual(Path(call["cwd"]).resolve(), Path(run["workspace"]).resolve())
            for flag in ("--restricted", "--strict-mcp-config", "--no-session-persistence"):
                self.assertIn(flag, call["args"])
            self.assertFalse([x for x in call["args"] if "dangerously" in x or "bypass" in x])
        tools = [c["args"][c["args"].index("--tools") + 1].split(",") for c in (edit, review)]
        self.assertEqual(tools, [["Read", "Grep", "Glob", "Edit", "Write"], ["Read", "Grep", "Glob"]])
        self.assertEqual(json.loads(review["args"][review["args"].index("--json-schema") + 1]), REVIEW_SCHEMA)
        self.assertIn('+    """Add two values."""', review["prompt"])

    def test_findings_go_back_to_the_editor(self):
        self.behave("reject_once")
        run = self.run_task()
        self.assertEqual((run["status"], run["attempt"]), ("verified", 2), run["summary"])
        self.assertIn("Add an example", self.calls()[2]["prompt"])

    def test_missing_review_answer_is_not_a_pass(self):
        self.behave("no_answer")
        run = self.run_task()
        self.assertEqual(run["status"], "blocked")
        self.assertIsNone(run["result"]["review"])

    def test_sign_in_and_old_version_are_explained(self):
        for behavior, text in (("signed_out", "claude auth login"), ("old_version", "최신 버전")):
            self.behave(behavior)
            run = self.run_task()
            self.assertEqual(run["status"], "blocked")
            self.assertIn(text, run["summary"])

    def test_preflight_checks_only_the_chosen_ai_and_hides_the_account(self):
        report = self.manager.preflight(self.sample["project"]["id"])
        self.assertTrue(report["ready"], report)
        self.assertNotIn("codex", [c["name"] for c in report["checks"]])
        self.assertNotIn("example.com", str(report))
        self.behave("signed_out")
        self.assertFalse(self.manager.preflight(self.sample["project"]["id"])["ready"])

    def test_roles_are_checked_and_default_to_codex(self):
        data = {"name": "x", "path": self.sample["project"]["path"], "allowed": ["*.py"]}
        config = validate_config(data)[2]
        self.assertEqual((config["editor"], config["reviewer"]), ("codex", "codex"))
        with self.assertRaises(Problem):
            validate_config({**data, "editor": "other"})
        with self.assertRaises(Problem):
            validate_config({**data, "claude_model": "--dangerous"})
        # A project saved by an older version still needs Codex, which is not installed here.
        old = {k: v for k, v in config.items() if k not in ("editor", "reviewer", "claude_model")}
        self.manager.store.execute("UPDATE projects SET config=?", (json.dumps(old),))
        with self.assertRaisesRegex(Problem, "Codex"):
            self.manager.start(self.sample["task"]["id"])

    def test_reviewer_sees_new_files_or_the_run_stops(self):
        repo = Path(self.sample["project"]["path"])
        (repo / "new.txt").write_text("brand new line", encoding="utf-8")
        self.assertIn("brand new line", review_diff(repo))
        for content in (b"\0binary", b"a" * 250000):
            (repo / "new.txt").write_bytes(content)
            with self.assertRaises(Halt):
                review_diff(repo)
        (repo / "new.txt").unlink()
        (repo / "calculator.py").write_text("# line\n" * 40000)
        with self.assertRaises(Halt):
            review_diff(repo)


if __name__ == "__main__":
    unittest.main()
