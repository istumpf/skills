"""Exercise the pr_status snapshot and wait loop with canned GitHub data."""

import importlib.util
import json
from pathlib import Path
import unittest
from unittest import mock

SCRIPT = Path(__file__).resolve().parent.parent / "skills/stacked-pr-feedback/scripts/pr_status.py"
spec = importlib.util.spec_from_file_location("pr_status", SCRIPT)
pr_status = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pr_status)

HEAD = "abc1234" + "0" * 33


def ai_body(sha, verdict="APPROVED", findings=()):
    data = {"verdict": {"overall": verdict}, "commitSha": sha, "findings": list(findings)}
    return "<!-- ai-review-comment -->\n# AI PR Review\n<!-- " + pr_status.AI_REVIEW_MARKER + "\n" + json.dumps(data) + "\n-->"


class CheckTests(unittest.TestCase):
    def test_counts_check_runs_and_status_contexts(self):
        summary = pr_status.summarize_checks([
            {"__typename": "CheckRun", "name": "build", "status": "COMPLETED", "conclusion": "SUCCESS"},
            {"__typename": "CheckRun", "name": "tests", "status": "IN_PROGRESS", "conclusion": ""},
            {"__typename": "CheckRun", "name": "lint", "status": "COMPLETED", "conclusion": "FAILURE"},
            {"__typename": "StatusContext", "context": "codeql", "state": "PENDING"},
            {"__typename": "CheckRun", "name": "docs", "status": "COMPLETED", "conclusion": "SKIPPED"},
        ])
        self.assertEqual(summary["counts"], {"FAILURE": 1, "PENDING": 2, "SKIPPED": 1, "SUCCESS": 1})
        self.assertEqual(summary["failing"], ["lint"])
        self.assertEqual(summary["pending"], ["codeql", "tests"])

    def test_queued_check_without_conclusion_is_pending(self):
        summary = pr_status.summarize_checks([{"name": "queued", "status": "QUEUED", "conclusion": None}])
        self.assertEqual(summary["pending"], ["queued"])


class AiReviewTests(unittest.TestCase):
    def test_reads_the_latest_block_and_its_findings(self):
        finding = {"severity": "warning", "title": "Bug", "file": "src/a.py", "line_range": "3-4", "description": "Fix it"}
        result = pr_status.ai_review(["hello", ai_body("old"), ai_body(HEAD, "MIXED", [finding])], HEAD)
        self.assertEqual(result["verdict"], "MIXED")
        self.assertTrue(result["current"])
        self.assertEqual(result["findings"][0]["title"], "Bug")

    def test_marks_a_review_of_an_older_commit_stale(self):
        self.assertFalse(pr_status.ai_review([ai_body("ffff999" + "1" * 33)], HEAD)["current"])

    def test_ignores_malformed_blocks_and_plain_comments(self):
        broken = "<!-- " + pr_status.AI_REVIEW_MARKER + " {not json -->"
        self.assertIsNone(pr_status.ai_review(["just a comment", broken], HEAD))


class ReviewerTests(unittest.TestCase):
    def test_review_of_the_head_commit_counts(self):
        reviews = [{"user": {"login": "bot"}, "commit_id": HEAD}]
        self.assertTrue(pr_status.reviewer_current("bot", HEAD, "2026-11-01T00:00:00Z", reviews, [], None))

    def test_comment_after_the_head_commit_counts_and_before_does_not(self):
        comment = {"user": {"login": "bot"}, "created_at": "2026-11-02T00:00:00Z", "body": "LGTM"}
        self.assertTrue(pr_status.reviewer_current("bot", HEAD, "2026-11-01T00:00:00Z", [], [comment], None))
        self.assertFalse(pr_status.reviewer_current("bot", HEAD, "2026-11-03T00:00:00Z", [], [comment], None))

    def test_ai_block_decides_by_its_commit_not_by_edit_time(self):
        body = ai_body("ffff999" + "1" * 33)
        comment = {"user": {"login": "bot"}, "updated_at": "2026-11-09T00:00:00Z", "body": body}
        ai = pr_status.ai_review([body], HEAD)
        self.assertFalse(pr_status.reviewer_current("bot", HEAD, "2026-11-01T00:00:00Z", [], [comment], ai))


def state(number, pending=(), reviewers=None, pr_state="OPEN", people=(), bots=0):
    return {"number": number, "url": f"u/{number}", "state": pr_state, "head": "abc1234", "review_decision": None,
            "checks": {"counts": {}, "failing": [], "pending": list(pending)},
            "reviewers": reviewers or {}, "ai_review": None, "feedback": {"people": list(people), "bots": bots}}


REVIEW = {"source": "review", "author": "maintainer", "url": "https://example.invalid/pull/1#review-1"}


class FeedbackTests(unittest.TestCase):
    def test_splits_unhandled_items_by_author_kind(self):
        items = [{**REVIEW, "bot": False, "comments": []}, {"source": "comment", "author": "scanner", "url": "c",
                                                           "bot": True, "comments": []}]
        self.assertEqual(pr_status.feedback_state(items), {"people": [REVIEW], "bots": 1})

    def test_status_line_and_report_name_unhandled_feedback(self):
        current = state(1, people=[REVIEW], bots=2)
        self.assertIn("unhandled: 1 from people, 2 from bots", pr_status.line(current))
        self.assertIn(REVIEW["url"], pr_status.report(current))
        self.assertNotIn("unhandled", pr_status.line(state(1)))


class WaitTests(unittest.TestCase):
    def run_main(self, snapshots, argv):
        lines, now = [], [0.0]
        queue = iter(snapshots)
        with mock.patch.object(pr_status, "load_prs", return_value=[{"number": 1}]), \
                mock.patch.object(pr_status, "snapshot", side_effect=lambda *_: next(queue)):
            code = pr_status.main(argv, clock=lambda: now[0],
                                  sleep=lambda s: now.__setitem__(0, now[0] + s), out=lines.append)
        return code, lines

    def test_settles_when_checks_finish_and_reviewer_is_current(self):
        code, lines = self.run_main(
            [state(1, ["tests"], {"bot": False}), state(1, ["tests"], {"bot": False}), state(1, [], {"bot": True})],
            ["1", "--wait", "--reviewer", "bot", "--interval", "30"])
        self.assertEqual(code, 0)
        self.assertEqual(len([l for l in lines if l.startswith("#1")]), 2)  # unchanged polls print nothing
        self.assertTrue(lines[-1].startswith("SETTLED"))

    def test_times_out_with_exit_8(self):
        code, lines = self.run_main([state(1, ["tests"])] * 10, ["1", "--wait", "--timeout", "60", "--interval", "30"])
        self.assertEqual(code, pr_status.TIMEOUT_EXIT)
        self.assertTrue(lines[-1].startswith("TIMEOUT"))

    def test_review_posted_while_checks_ran_ends_the_wait_with_exit_9(self):
        code, lines = self.run_main([state(1, ["tests"]), state(1, [], people=[REVIEW], bots=1)],
                                    ["1", "--wait", "--interval", "30"])
        self.assertEqual(code, pr_status.FEEDBACK_EXIT)
        self.assertTrue(any(l.startswith("SETTLED") for l in lines))
        self.assertEqual(lines[-1], f"FEEDBACK: #1 review by maintainer: {REVIEW['url']}")

    def test_bot_summaries_alone_do_not_hold_the_result(self):
        code, _ = self.run_main([state(1, [], bots=3)], ["1", "--wait"])
        self.assertEqual(code, 0)

    def test_closed_prs_count_as_settled(self):
        code, _ = self.run_main([state(1, ["tests"], pr_state="MERGED")], ["1", "--wait"])
        self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main()
