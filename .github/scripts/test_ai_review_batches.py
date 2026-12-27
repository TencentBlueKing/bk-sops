import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("ai_review", Path(__file__).with_name("ai_review.py"))
review = importlib.util.module_from_spec(spec)
spec.loader.exec_module(review)


def file_diff(path, content):
    return f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n".encode() + content


class BatchTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        (self.work / "source").mkdir()
        self.meta = {
            "repo": "owner/repo",
            "number": 1,
            "head": "abc",
            "merge_base": "def",
            "omitted": [],
            "previous": [],
        }
        self.empty = {"findings": [], "limitations": "", "followups": []}
        self.finding = {"path": "a", "side": "RIGHT", "line": 4, "priority": "P2", "title": "问题", "body": "影响"}
        self.files = {path: b"@@ -3 +4 @@\n-old\n+" + b"x" * 210000 + b"\n" for path in ("a", "b")}
        self.prompts = []
        sleep = patch.object(review.time, "sleep")
        self.sleep = sleep.start()
        self.addCleanup(sleep.stop)
        env = patch.dict(
            os.environ,
            {
                "AI_REVIEW_MODEL": "test-model",
                "CODEBUDDY_API_KEY": "model-secret",
                "GITHUB_OUTPUT": str(self.work / "output"),
            },
        )
        env.start()
        self.addCleanup(env.stop)

    def execute(self, *responses, limited_calls=()):
        self.meta["anchors"] = {path: review.changed_lines(data.decode()) for path, data in self.files.items()}
        (self.work / "metadata.json").write_text(json.dumps(self.meta))
        (self.work / "diff.txt").write_bytes(b"".join(file_diff(path, data) for path, data in self.files.items()))
        answers = iter(responses)

        def complete(command, **options):
            self.prompts.append(options["input"])
            if len(self.prompts) in limited_calls:
                options["stderr"].write(b"AI_REVIEW_HTTP=429\n")
            answer = next(answers)
            if answer is not None:
                result = {"type": "result", "subtype": "success", "structured_output": answer}
                options["stdout"].write(json.dumps(result))
            return subprocess.CompletedProcess(command, 0)

        with patch.object(review.subprocess, "run", side_effect=complete):
            review.run_review(self.work, "fake")
        self.meta = json.loads((self.work / "metadata.json").read_text())
        return json.loads((self.work / "review.json").read_text())

    def test_small_diff_retries_only_empty_output(self):
        self.files = {"a": b"@@ -3 +4 @@\n-old\n+new\n"}
        with self.assertLogs(level="INFO") as captured:
            self.assertEqual(self.execute(None, self.empty), self.empty)
        logs = "\n".join(captured.output)
        self.sleep.assert_called_once_with(5)
        self.assertIn("Review batch 1/1", logs)
        self.assertIn("Retrying once (2/2)", logs)
        for private in ("model-secret", "diff --git", "+new", "-old"):
            self.assertNotIn(private, logs)
        self.assertIn("完整 diff", self.prompts[0])
        self.assertIn("上次输出为空", self.prompts[1])
        self.assertNotIn("coverage", self.meta)

    def test_429_stops_retries_and_remaining_batches(self):
        with self.assertRaisesRegex(ValueError, "429"):
            self.execute(None, limited_calls=(1,))
        self.sleep.assert_not_called()
        self.assertEqual(len(self.prompts), 1)
        self.assertEqual((self.work / "output").read_text(), "failure_reason=rate_limit\n")
        self.assertFalse((self.work / "review.json").exists())

    def test_429_keeps_verified_batch_and_skips_cross_file(self):
        value = self.execute(self.empty, None, limited_calls=(2,))
        self.assertEqual(len(self.prompts), 2)
        self.assertIn("HTTP 429", review.render_review(value, self.meta))
        self.assertEqual((self.work / "output").read_text(), "partial=true\n")

    def test_429_during_cross_file_review_marks_partial(self):
        value = self.execute(self.empty, self.empty, None, limited_calls=(3,))
        self.assertIn("跨模块复查（推理请求收到 HTTP 429）", review.render_review(value, self.meta))

    def test_cli_recovers_from_429(self):
        self.files = {"a": b"@@ -3 +4 @@\n-old\n+new\n"}
        self.assertEqual(self.execute(self.empty, limited_calls=(1,)), self.empty)
        self.assertNotIn("coverage", self.meta)

    def test_retry_never_sleeps_past_budget(self):
        with patch.object(review.time, "monotonic", return_value=896), patch.object(
            review, "invoke_model", return_value=None
        ) as invoke:
            result = review.review_batch(self.work, "fake", "model", "key", {}, b"", "", 900)
        invoke.assert_called_once()
        self.assertEqual(result, (None, "预算不足"))
        self.sleep.assert_not_called()

    def test_all_empty_stops_without_result(self):
        with self.assertRaises(ValueError):
            self.execute(None, None, None, None)
        self.assertEqual(len(self.prompts), 4)
        self.assertFalse((self.work / "review.json").exists())

    def test_merge_cross_file_findings_and_review_history_once(self):
        self.meta["previous"] = [{**self.finding, "id": "F-old"}]
        outcome = {"id": "F-old", "status": "unknown", "body": "无法确认", "evidence": None}
        first = {**self.empty, "findings": [self.finding], "followups": [outcome]}
        cross = {**self.empty, "findings": [{**self.finding, "priority": "P1"}]}
        value = self.execute(first, self.empty, cross)
        self.assertEqual(value["followups"], [outcome])
        self.assertEqual(value["findings"], cross["findings"])
        self.assertEqual(sum("F-old" in p for p in self.prompts), 1)
        self.assertIn("跨模块复查", self.prompts[-1])
        self.assertEqual(self.meta["coverage"]["total"], 0)

    def test_wrong_batch_anchor_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "validation"):
            self.execute({**self.empty, "findings": [{**self.finding, "path": "b"}]})
        self.assertEqual(len(self.prompts), 1)

    def test_credential_in_later_batch_aborts_entire_review(self):
        with self.assertRaisesRegex(ValueError, "Credential"):
            self.execute(self.empty, {**self.empty, "limitations": "model-secret"})
        self.assertFalse((self.work / "review.json").exists())

    def test_exhausted_batch_budget_never_renders_clean(self):
        with patch.object(review, "MAX_BATCHES", 1):
            value = self.execute(self.empty)
        body = review.render_review(value, self.meta)
        self.assertIn("部分审查", body)
        self.assertIn("b LEFT 3", body)
        self.assertIn("跨模块复查", body)
        self.assertNotIn("✅ 本次未发现", body)
        self.assertEqual((self.work / "output").read_text(), "partial=true\n")

    def test_empty_batch_does_not_discard_successful_batch(self):
        value = self.execute(None, None, self.empty)
        self.assertIn("两次空输出", review.render_review(value, self.meta))
        self.assertEqual(len(self.prompts), 3)

    def test_unsplittable_line_is_explicit(self):
        self.files["a"] = b"@@ -0,0 +1,2 @@\n+" + b"x" * 401000 + b"\n+valid\n"
        value = self.execute(self.empty)
        self.assertIn("a RIGHT 1 单行超限", review.render_review(value, self.meta))
        self.assertIn("@@ -0,0 +2,1 @@", self.prompts[0])

    def test_oversized_line_reports_only_affected_sides(self):
        """Report the actual coordinates of skipped additions, deletions and context."""
        for prefix, expected in (
            (b"@@ -41,0 +42 @@\n+", "RIGHT 42"),
            (b"@@ -12 +11,0 @@\n-", "LEFT 12"),
            (b"@@ -12 +42 @@\n ", "LEFT 12 / RIGHT 42"),
        ):
            with self.subTest(prefix=prefix):
                hunk = prefix + b"x" * review.MAX_BATCH_BYTES + b"\n"
                skipped = []
                self.assertEqual(list(review.split_hunk(b"", hunk, skipped, "a")), [])
                self.assertEqual(skipped, [f"a {expected} 单行超限"])

    def test_hunks_preserve_anchors_for_dense_and_oversized_changes(self):
        for content in (
            b"@@ -0,0 +1,25000 @@\n" + b"+x\n" * 25000,
            b"@@ -12,2 +42,2 @@\n-" + b"x" * 230000 + b"\n-y\n+z\n+" + b"x" * 230000 + b"\n",
            b"@@ -12 +42 @@\n-x\n+" + b"x" * 230000 + b"\n@@ -99 +125 @@\n-" + b"x" * 230000 + b"\n+z\n",
        ):
            anchors = {"a": review.changed_lines(content.decode())}
            skipped = []
            batches = review.plan_batches(file_diff("a", content), {"anchors": anchors}, skipped)
            self.assertFalse(skipped)
            self.assertGreater(len(batches), 1)
            for data, locations in batches:
                self.assertLessEqual(len(data), review.MAX_BATCH_BYTES)
                self.assertEqual(review.changed_lines(data.decode()), locations["a"])
                review.output_schema(locations)
            for side in ("LEFT", "RIGHT"):
                self.assertEqual([n for _, batch in batches for n in batch["a"][side]], anchors["a"][side])

    def test_deadline_after_first_batch(self):
        with patch.object(review.time, "monotonic", side_effect=[0, 1, 2, 901]):
            value = self.execute(self.empty)
        self.assertEqual(len(self.prompts), 1)
        self.assertIn("预算不足", review.render_review(value, self.meta))

    def test_many_findings_keep_high_priority_and_disclose_overflow(self):
        items = [{**self.finding, "title": str(i)} for i in range(8)]
        urgent = {**self.finding, "path": "b", "priority": "P1"}
        value = self.execute({**self.empty, "findings": items}, {**self.empty, "findings": [urgent]}, self.empty)
        self.assertEqual(value["findings"][0], urgent)
        self.assertEqual(len(value["findings"]), 8)
        self.assertIn("另有 1 项", review.render_review(value, self.meta))

    def test_git_file_boundaries_and_type_changes(self):
        first = file_diff("one", b"@@ -1 +0,0 @@\n-old\n")
        second = file_diff("one", b"@@ -0,0 +1 @@\n+new\n")
        other = file_diff("two", b"@@ -1 +1 @@\n-old\n+diff --git a/b b/b\n")
        self.assertEqual(list(review.file_patches(first + second + other)), [first + second, other])
        self.assertEqual(review.changed_lines((first + second).decode()), {"LEFT": [1], "RIGHT": [1]})
