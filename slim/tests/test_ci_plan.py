"""Unit tests for the Stage-1 typed slim-bundle workflow planner."""

from __future__ import annotations

import json
import unittest

import ci_plan


class SlimBundlePlanTests(unittest.TestCase):
    def test_pull_request_skips_windows_signing_and_release(self) -> None:
        plan = ci_plan.compute_plan(event_name="pull_request", ref="refs/pull/42/merge")
        self.assertFalse(plan.sign_windows)
        self.assertFalse(plan.is_release_tag)
        self.assertEqual(
            json.loads(json.dumps(plan.to_wire())),
            {"sign_windows": False, "is_release_tag": False},
        )

    def test_push_main_signs_windows_without_release(self) -> None:
        plan = ci_plan.compute_plan(event_name="push", ref="refs/heads/main")
        self.assertTrue(plan.sign_windows)
        self.assertFalse(plan.is_release_tag)

    def test_tag_push_signs_windows_and_enables_release(self) -> None:
        plan = ci_plan.compute_plan(event_name="push", ref="refs/tags/v0.1.0")
        self.assertTrue(plan.sign_windows)
        self.assertTrue(plan.is_release_tag)

    def test_workflow_dispatch_signs_windows(self) -> None:
        plan = ci_plan.compute_plan(event_name="workflow_dispatch", ref="refs/heads/main")
        self.assertTrue(plan.sign_windows)
        self.assertFalse(plan.is_release_tag)


if __name__ == "__main__":
    unittest.main()
