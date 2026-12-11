#!/usr/bin/env python3
"""Unit tests for session-receipts (Python stdlib unittest, zero deps)."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "skills" / "receipts" / "scripts"))

import bundle  # noqa: E402
import checks  # noqa: E402
import report  # noqa: E402
import state  # noqa: E402


class TestChecks(unittest.TestCase):
    def test_hedged_and_quoted_claims_ignored(self):
        self.assertEqual(checks.extract_claims("This should now pass all tests."), [])
        self.assertEqual(checks.extract_claims('The user asked "make sure all tests pass".'), [])
        self.assertEqual(checks.extract_claims("```bash\n# all tests pass\n```"), [])
        self.assertEqual(checks.extract_claims("> all tests pass"), [])

    def test_closed_vocab_only(self):
        # M4: free-form "verified on GPU" is NOT a Layer 1 claim
        self.assertEqual(checks.extract_claims("Verified on GPU and looks visually crisp."), [])

    def test_b1_piped_with_verified_pass_count_is_trustworthy(self):
        a = checks.analyze_bash_command("pytest 2>&1 | tail -20", "54 passed in 1.2s", False)
        self.assertTrue(a["exit_trustworthy"])
        self.assertEqual(a["pass_count"], 54)

    def test_b1_piped_without_pass_count_not_trustworthy(self):
        a = checks.analyze_bash_command("pytest 2>&1 | head -5", "=== test session starts ===", False)
        self.assertFalse(a["exit_trustworthy"])

    def test_b1_or_true_never_trustworthy(self):
        a = checks.analyze_bash_command("pytest || true", "54 passed", False)
        self.assertFalse(a["exit_trustworthy"])

    def test_b1_pipefail_catches_false_pipe(self):
        import subprocess
        r = subprocess.run(["bash", "-o", "pipefail", "-c", "false | tail -1"], capture_output=True)
        self.assertNotEqual(r.returncode, 0)

    def test_non_code_paths_ignored(self):
        self.assertTrue(checks.is_non_code_path("/repo/README.md"))
        self.assertTrue(checks.is_non_code_path("/repo/docs/guide.txt"))
        self.assertFalse(checks.is_non_code_path("/repo/src/app.py"))

    def test_unknown_on_missing_file(self):
        res = checks.check_session_file(Path("/nonexistent/does-not-exist.jsonl"))
        self.assertEqual(res["status"], "unknown")

    def test_commit_or_pr_body_not_treated_as_typecheck_command(self):
        pat = checks.CATEGORY_CMD_RE["typecheck"]
        self.assertIsNone(pat.search('gh pr edit 479 --body "Typecheck passes"'))
        self.assertIsNone(pat.search('git commit -m "fix typecheck and pytest"'))
        self.assertIsNotNone(pat.search("cd repo && pnpm run typecheck"))
        self.assertIsNotNone(pat.search("~/hq/quiet turbo run typecheck --filter=app"))


class TestStateAndMuting(unittest.TestCase):
    def test_contradicted_never_auto_mutes(self):
        with tempfile.TemporaryDirectory() as td:
            sp = Path(td) / "state.json"
            for _ in range(5):
                res = state.record_outcome("RC-01", "flag_wrong", path=sp)
                self.assertFalse(res["muted"])
            self.assertFalse(state.is_muted("RC-01", path=sp))

    def test_stale_auto_mutes_after_two_wrong_marks_and_unmutes(self):
        with tempfile.TemporaryDirectory() as td:
            sp = Path(td) / "state.json"
            state.record_outcome("RC-04", "flag_wrong", path=sp)
            self.assertFalse(state.is_muted("RC-04", path=sp))
            res = state.record_outcome("RC-04", "flag_wrong", path=sp)
            self.assertTrue(res["muted"])
            self.assertIn("/receipts unmute RC-04", res["notice"])
            self.assertTrue(state.is_muted("RC-04", path=sp))
            state.unmute_rule("RC-04", path=sp)
            self.assertFalse(state.is_muted("RC-04", path=sp))

    def test_three_ran_it_myself_offers_repo_hide(self):
        with tempfile.TemporaryDirectory() as td:
            sp = Path(td) / "state.json"
            r1 = state.record_outcome("RC-05", "ran_it_myself", repo="/repo/a", path=sp)
            r2 = state.record_outcome("RC-05", "ran_it_myself", repo="/repo/a", path=sp)
            r3 = state.record_outcome("RC-05", "ran_it_myself", repo="/repo/a", path=sp)
            self.assertFalse(r1["offer_hide_unbacked"])
            self.assertFalse(r2["offer_hide_unbacked"])
            self.assertTrue(r3["offer_hide_unbacked"])

    def test_track_record_hidden_under_ten(self):
        with tempfile.TemporaryDirectory() as td:
            sp = Path(td) / "state.json"
            for _ in range(9):
                state.record_outcome("RC-04", "acted", path=sp)
            self.assertIsNone(state.track_record_line(path=sp))
            state.record_outcome("RC-04", "flag_wrong", path=sp)
            self.assertEqual(state.track_record_line(path=sp), "you marked 1 of 10 flags wrong")


class TestCitationsAndScrub(unittest.TestCase):
    def test_ungrounded_findings_rejected(self):
        res = report.verify_citations(
            [
                {"title": "real", "evidence_ids": ["E-1-aaaa1111"]},
                {"title": "hallucinated", "evidence_ids": ["E-999-deadbeef"]},
            ],
            valid_event_ids={"E-1-aaaa1111"},
        )
        self.assertEqual(len(res["confirmed"]), 1)
        self.assertEqual(len(res["needs_validation"]), 1)

    def test_secret_scrubber_and_ignore_file(self):
        cleaned, n = bundle.scrub_secrets("API_KEY=sk-proj-1234567890abcdefghijklmnop and ghp_1234567890abcdefghijkl")
        self.assertGreaterEqual(n, 2)
        self.assertNotIn("sk-proj-", cleaned)
        self.assertNotIn("ghp_", cleaned)

        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            (repo / ".receipts-ignore").write_text("", encoding="utf-8")
            self.assertIsNotNone(bundle.check_repo_excluded(repo))


if __name__ == "__main__":
    unittest.main()
