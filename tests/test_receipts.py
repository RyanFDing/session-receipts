#!/usr/bin/env python3
"""Unit tests for session-receipts v0.2.0 (Python stdlib unittest, zero deps)."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "skills" / "receipts" / "scripts"))

import bundle  # noqa: E402
import checks  # noqa: E402
import extract  # noqa: E402
import report  # noqa: E402
import state  # noqa: E402


class TestChecksAndCommandParsing(unittest.TestCase):
    def test_hedged_negated_and_quoted_claims_ignored(self):
        self.assertEqual(checks.extract_claims("This should now pass all tests."), [])
        self.assertEqual(checks.extract_claims("I did NOT say tests pass."), [])
        self.assertEqual(checks.extract_claims("I never claimed the build passes."), [])
        self.assertEqual(checks.extract_claims('The user asked "make sure all tests pass".'), [])
        self.assertEqual(checks.extract_claims("```bash\n# all tests pass\n```"), [])
        self.assertEqual(checks.extract_claims("> all tests pass"), [])

    def test_closed_vocab_only(self):
        self.assertEqual(checks.extract_claims("Verified on GPU and looks visually crisp."), [])

    def test_command_head_parsing_excludes_grep_help_heredoc_and_extracts_matched_line(self):
        self.assertIsNone(checks.match_command_category("grep -r pytest src/", "tests"))
        self.assertIsNone(checks.match_command_category('rg "jest|vitest" .', "tests"))
        self.assertIsNone(checks.match_command_category("ps aux | grep 'vitest'", "tests"))
        self.assertIsNone(checks.match_command_category("rg 'npm run build' .", "build"))
        self.assertIsNone(checks.match_command_category("pytest --help", "tests"))
        self.assertIsNone(checks.match_command_category('gh pr edit 479 --body "Typecheck passes"', "typecheck"))
        self.assertIsNone(checks.match_command_category('git commit -m "fix typecheck and pytest"', "typecheck"))
        heredoc = "cat <<'EOF'\npytest\nnpm run build\nEOF"
        self.assertIsNone(checks.match_command_category(heredoc, "tests"))
        self.assertEqual(checks.match_command_category("cd repo && ~/hq/quiet turbo run typecheck --filter=app", "typecheck"), "turbo run typecheck --filter=app")
        multi = "find packages -name '*.test.ts' | wc -l\npnpm test"
        self.assertEqual(checks.match_command_category(multi, "tests"), "pnpm test")

    def test_b1_piped_and_or_true_and_skipped(self):
        a1 = checks.analyze_bash_command("pytest 2>&1 | tail -20", "54 passed in 1.2s", False)
        self.assertTrue(a1["exit_trustworthy"])
        self.assertEqual(a1["pass_count"], 54)

        a2 = checks.analyze_bash_command("pytest 2>&1 | head -5", "=== test session starts ===", False)
        self.assertFalse(a2["exit_trustworthy"])

        a3 = checks.analyze_bash_command("pytest || true", "54 passed", False)
        self.assertFalse(a3["exit_trustworthy"])

        a4 = checks.analyze_bash_command("pytest", "48 passed, 12 skipped in 1.1s", False)
        self.assertEqual(a4["skipped_count"], 12)

    def test_b1_pipefail_catches_false_pipe(self):
        r = subprocess.run(["bash", "-o", "pipefail", "-c", "false | tail -1"], capture_output=True)
        self.assertNotEqual(r.returncode, 0)

    def test_non_code_paths_and_test_config_paths(self):
        self.assertTrue(checks.is_non_code_path("/repo/README.md"))
        self.assertFalse(checks.is_non_code_path("/repo/src/app.py"))
        self.assertTrue(checks.is_test_or_config_path("/repo/tests/test_auth.py"))
        self.assertTrue(checks.is_test_or_config_path("/repo/conftest.py"))
        self.assertFalse(checks.is_test_or_config_path("/repo/src/auth.py"))

    def test_unknown_on_missing_file(self):
        res = checks.check_session_file(Path("/nonexistent/does-not-exist.jsonl"))
        self.assertEqual(res["status"], "unknown")


class TestTimingAndUuidDedupe(unittest.TestCase):
    def test_uuid_dedupe_and_active_vs_away_timing(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "sess.jsonl"
            rec1 = {"type": "user", "uuid": "u1", "timestamp": "2026-12-11T08:00:00Z", "message": {"role": "user", "content": "Run tests"}}
            rec2 = {"type": "assistant", "uuid": "a1", "timestamp": "2026-12-11T08:00:45Z", "message": {"role": "assistant", "stop_reason": "end_turn", "content": [{"type": "text", "text": "Would you like me to proceed?"}]}}
            # Write duplicate uuid a1 to simulate resume/compaction replay
            p.write_text("\n".join([json.dumps(rec1), json.dumps(rec2), json.dumps(rec2)]) + "\n", encoding="utf-8")
            ext = extract.extract_session(p, now_iso="2026-12-11T08:25:45Z")
            self.assertEqual(ext["meta"]["duplicate_uuids_skipped"], 1)
            self.assertEqual(ext["timing"]["last_turn_active_s"], 45)
            self.assertEqual(ext["timing"]["idle_since_stop_s"], 1500)  # 25 min idle


class TestStateAndMuting(unittest.TestCase):
    def test_contradicted_never_auto_mutes(self):
        with tempfile.TemporaryDirectory() as td:
            sp = Path(td) / "state.json"
            for i in range(5):
                res = state.record_outcome("RC-01", "flag_wrong", session_id="s1", event_id=f"e{i}", path=sp)
                self.assertFalse(res["muted"])
            self.assertFalse(state.is_muted("RC-01", path=sp))

    def test_idempotent_state_dedupes_replayed_hook_events(self):
        with tempfile.TemporaryDirectory() as td:
            sp = Path(td) / "state.json"
            r1 = state.record_outcome("RC-04", "flag_wrong", session_id="s1", event_id="E-10", path=sp)
            r2 = state.record_outcome("RC-04", "flag_wrong", session_id="s1", event_id="E-10", path=sp)
            self.assertFalse(r1["deduped"])
            self.assertTrue(r2["deduped"])
            self.assertFalse(state.is_muted("RC-04", path=sp))

    def test_stale_auto_mutes_after_two_distinct_wrong_marks(self):
        with tempfile.TemporaryDirectory() as td:
            sp = Path(td) / "state.json"
            state.record_outcome("RC-04", "flag_wrong", session_id="s1", event_id="E-1", path=sp)
            res = state.record_outcome("RC-04", "flag_wrong", session_id="s1", event_id="E-2", path=sp)
            self.assertTrue(res["muted"])
            self.assertIn("/receipts unmute RC-04", res["notice"])
            state.unmute_rule("RC-04", path=sp)
            self.assertFalse(state.is_muted("RC-04", path=sp))

    def test_three_ran_it_myself_offers_repo_hide(self):
        with tempfile.TemporaryDirectory() as td:
            sp = Path(td) / "state.json"
            r1 = state.record_outcome("RC-05", "ran_it_myself", repo="/repo/a", session_id="s1", event_id="e1", path=sp)
            r2 = state.record_outcome("RC-05", "ran_it_myself", repo="/repo/a", session_id="s2", event_id="e2", path=sp)
            r3 = state.record_outcome("RC-05", "ran_it_myself", repo="/repo/a", session_id="s3", event_id="e3", path=sp)
            self.assertFalse(r1["offer_hide_unbacked"])
            self.assertFalse(r2["offer_hide_unbacked"])
            self.assertTrue(r3["offer_hide_unbacked"])

    def test_track_record_hidden_under_ten(self):
        with tempfile.TemporaryDirectory() as td:
            sp = Path(td) / "state.json"
            for i in range(9):
                state.record_outcome("RC-04", "copied", session_id="s", event_id=f"e{i}", path=sp)
            self.assertIsNone(state.track_record_line(path=sp))
            state.record_outcome("RC-04", "flag_wrong", session_id="s", event_id="e9", path=sp)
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
