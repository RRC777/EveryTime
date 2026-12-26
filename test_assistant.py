"""Regression tests use an isolated database and do not start a model."""
import json
from datetime import datetime
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import assistant_plan as plan
import planner


class PlanTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.enterContext(patch.object(planner, "DB", Path(temp.name) / "test.db"))
        planner.initialize()
        # Isolate budget arithmetic from the real time left until midnight.
        self.enterContext(patch.object(planner, "local_now", return_value=datetime(2026, 12, 20, 10, tzinfo=planner.LOCAL)))
        self.day = planner.today()
        self.blank = planner.snapshot(self.day)
        self.actions = [
            dict(op="budget", minutes=90),
            dict(op="add", title="粗剪", estimate=60, priority="优先", steps=["剪辑", "导出"]),
            dict(op="add", title="整理", estimate=50, priority="常规", steps=[])]
        self.before = plan.process(self.blank, self.actions, commit=True)
        self.first, self.second = self.before["tasks"]

    def test_preview_and_stale(self):
        actions = [dict(op="interrupt", minutes=20, reason="电话")]
        proposed = plan.process(self.before, actions)
        self.assertEqual(proposed["plan"][1]["deferred"], 40)
        self.assertEqual(planner.snapshot(self.day), self.before)
        planner.adjust(self.day, 95)
        with self.assertRaisesRegex(ValueError, "失效"):
            plan.process(self.before, actions, commit=True)
        self.assertEqual(planner.snapshot(self.day)["lost"], 0)

    def test_rollback(self):
        with self.assertRaises(ValueError):
            plan.process(self.before, [dict(op="budget", minutes=400),
                                      dict(op="priority", id=999, priority="常规")], commit=True)
        self.assertEqual(planner.snapshot(self.day), self.before)

    def test_reject_duplicate_task(self):
        with self.assertRaises(ValueError):
            plan.process(self.before, self.actions, commit=True)
        self.assertEqual(planner.snapshot(self.day), self.before)

    def test_step_progress(self):
        task = self.first
        step = task["steps"][0]["id"]
        with self.assertRaises(ValueError):
            plan.process(self.before, [dict(op="progress", id=task["id"], percent=40)])
        result = plan.process(self.before, [dict(op="step", id=task["id"], step_id=step,
                                                done=True, planned=True)], commit=True)
        self.assertEqual(result["tasks"][0]["progress"], 50)
        self.assertEqual(result, planner.snapshot(self.day))

    def test_combined_disruption(self):
        model = Mock()
        model.ask.return_value = ("test", json.dumps(dict(reply="test", actions=[
            dict(op="interrupt", reason="电话", minutes=20), dict(op="budget", minutes=70),
            dict(op="remaining", id=self.second["id"], minutes=10)])))
        _, _, actions, result = plan.ask(model, self.before, "", "电话20分钟", True)
        self.assertEqual(len(actions), 1)
        self.assertEqual(result["available"], 70)
        self.assertEqual(result["plan"][1]["deferred"], 40)
        saved = plan.process(self.before, actions, commit=True)
        with self.assertRaisesRegex(ValueError, "相同突发"):
            plan.process(saved, actions, commit=True)

    def test_available_and_spent(self):
        result = plan.process(self.before, [dict(op="available", minutes=50),
                              dict(op="spent", id=self.first["id"], minutes=30)], commit=True)
        self.assertEqual(result["budget"], 80)
        with self.assertRaisesRegex(ValueError, "倒扣"):
            plan.process(result, [dict(op="spent", id=self.first["id"], minutes=20)])
        self.assertEqual(result["available"], 50)

    def test_invalid_actions(self):
        for bad in [dict(op="delete", id=1), dict(op="budget", minutes=True),
                    dict(op="budget", minutes=100, sql="x"), dict(op="budget", minutes=1500)]:
            with self.assertRaises(ValueError):
                plan.process(self.before, [bad], commit=True)
        self.assertEqual(planner.snapshot(self.day), self.before)

    def test_chat_does_not_execute(self):
        model = Mock()
        model.ask.return_value = ("test", json.dumps(dict(reply="test", actions=self.actions)))
        self.assertEqual(plan.ask(model, self.before, "", "只是想想", False)[2:], ([], None))
        self.assertEqual(planner.snapshot(self.day), self.before)

    def test_advice(self):
        self.assertIn("超出 20 分钟", planner.advice(self.before))
        self.assertIn("剪辑", planner.advice(self.before))
        zero = plan.process(self.before, [dict(op="budget", minutes=0)])
        self.assertIn("用完", planner.advice(zero))
        self.assertIn("助手", planner.advice(self.blank))

    def test_blocked(self):
        state = dict(op="state", id=self.first["id"], state="受阻", blocker="等反馈", next_step="核对")
        result = plan.process(self.before, [state])
        self.assertEqual(result["plan"][-1]["assigned"], 0)
        self.assertIn("等反馈", plan.changes(self.before, result))


if __name__ == "__main__":
    unittest.main()
