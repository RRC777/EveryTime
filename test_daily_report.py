"""Task-based timing and Codex reporting, using an isolated database."""
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import assistant_plan
import planner


class Journal(TestCase):
    def setUp(self):
        tmp = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(planner, "DB", Path(tmp)/"journal.db"))
        now = datetime(2027, 1, 1, 8, tzinfo=planner.LOCAL)
        self.enterContext(patch.object(planner,"local_now",return_value=now))
        planner.initialize()
        self.day = "2026-12-31"
        self.key = planner.create_task(self.day, dict(title="剪辑",spent=10), "  初剪  \n\n导出")
        self.a, self.b = self.task()["steps"]

    def task(self):
        return next(t for t in planner.snapshot(self.day)["tasks"] if t["id"]==self.key)

    def change(self, step, **fields):
        planner.save_step(self.day, self.key, step_id=step["id"], **fields)

    def test_actual_minutes_and_corrections(self):
        self.assertEqual(self.task()["estimate"], 0)
        self.change(self.a, done=True, minutes=35)
        self.assertEqual(self.task()["spent"],45)
        self.assertEqual(self.task()["progress"],50)
        self.change(self.a, done=True, minutes=35)
        self.change(self.a, minutes=30)
        self.change(self.a, title="粗剪",position=2)
        self.assertEqual(self.task()["spent"],40)
        self.change(self.b, done=True, minutes=15)
        self.assertEqual(self.task()["state"],"已完成")
        self.assertEqual(planner.snapshot(self.day)["progress"],100)
        self.assertEqual(planner.report()["工作已登记分钟"],55)
        with self.assertRaises(ValueError):
            planner.save_task(self.day, dict(spent=40), self.key)
        with self.assertRaises(ValueError):
            self.change(self.b,done=False,expected=self.b)
        self.change(self.b,done=False)
        self.assertEqual(self.task()["spent"],40)
        self.assertIsNone(self.task()["steps"][0]["minutes"])
        self.change(self.a,remove=True)
        self.assertEqual(self.task()["spent"],10)
        self.assertEqual(self.task()["progress"],0)

    def test_invalid_minutes_and_stale_writes(self):
        for n in (0, -1, 1441, 2.5, True):
            with self.assertRaises(ValueError):
                self.change(self.a,done=True,minutes=n)
        with self.assertRaises(ValueError):
            self.change(self.a,minutes=1)
        self.change(self.a,done=True,minutes=20,expected=self.a)
        with self.assertRaises(ValueError):
            self.change(self.a,done=True,minutes=25,expected=self.a)
        self.assertEqual(self.task()["spent"],30)

    def test_backfill_existing_completed_steps_uses_old_total(self):
        self.change(self.a, done=True)
        self.change(self.b, done=True)
        self.change(self.a, minutes=6)
        self.assertEqual(self.task()["spent"],10)
        self.change(self.b, minutes=4)
        self.assertEqual(self.task()["spent"],10)
        self.assertEqual(planner.report()["任务清单"][0]["其中未分配到步骤的分钟"],0)
        self.change(self.a, minutes=5)
        self.assertEqual(self.task()["spent"],9)

    def test_all_tasks_including_untimed_and_incomplete(self):
        self.change(self.a, done=True, minutes=42)
        self.change(self.b, planned=False)
        planner.save_task(self.day,dict(title="等待",state="受阻",blocker="缺少设计稿"))
        planner.save_task(self.day,dict(title="待办"))
        legacy = planner.save_task(self.day,dict(title="旧任务",spent=12))
        planner.save_step(self.day,legacy,title="审片",done=True)
        planner.adjust(self.day,15,"会议")
        planner.save_task(planner.today(),dict(title="跨年后"))
        report = planner.report()
        self.assertEqual(report["日期"],self.day)
        self.assertEqual(report["任务数"],4)
        self.assertEqual(report["完成任务"],1)
        self.assertEqual(report["完成步骤"],2)
        self.assertEqual(report["步骤数"],3)
        self.assertEqual(report["已完成但未分步计时"],1)
        self.assertEqual(report["工作已登记分钟"],64)
        self.assertEqual(report["另计突发分钟"],15)
        self.assertEqual(report["任务清单"][0]["其中未分配到步骤的分钟"],10)
        self.assertIn("缺少设计稿",str(report))
        self.assertIn("导出",str(report))
        self.assertNotIn("跨年后",str(report))
        self.assertEqual(planner.report("2026-12-30")["任务数"],0)

    def test_review_no_estimates(self):
        for i in range(6):
            planner.save_task(self.day,dict(title="设计",progress=100,spent=30+i))
        self.assertEqual(planner.snapshot(self.day)["progress"],86)
        summary=planner.review(self.day)
        self.assertEqual(summary["spent"],205)
        self.assertNotIn("超过估时",str(summary["trends"]))

    def test_commit_report_only_if_current(self):
        before = planner.snapshot(self.day)
        model = Mock()
        model.cancelled.is_set.return_value = False
        model.ask.return_value = "Codex","生成的日报"
        assistant_plan.generate_report(model, self.day)
        self.assertIn("导出", model.ask.call_args.args[0][1]["content"])
        self.assertNotIn("estimate", model.ask.call_args.args[0][1]["content"])
        self.assertTrue(planner.same_records(before,planner.snapshot(self.day)))
        saved = planner.review(self.day)["report"]
        self.assertFalse(saved["stale"])
        self.change(self.a,done=True,minutes=45)
        with self.assertRaises(ValueError):
            planner.save_report(self.day, saved["version"], "过期内容")
        saved = planner.review(self.day)["report"]
        self.assertTrue(saved["stale"])
        self.assertEqual(saved["body"], "生成的日报")
        self.assertIsNone(planner.review(planner.today())["report"])

    def test_assistant_step_time_no_double_count(self):
        day = planner.today()
        task = planner.create_task(day,dict(title="样片"),"导出\n核对")
        before = planner.snapshot(day)
        step = before["tasks"][0]["steps"][0]
        action = dict(op="time_step",id=task,step_id=step["id"],minutes=18)
        preview = assistant_plan.process(before,[action])
        self.assertEqual(preview["spent"],18)
        self.assertEqual(planner.snapshot(day)["spent"],0)
        with self.assertRaises(ValueError):
            assistant_plan.process(before,[action,dict(op="spent",id=task,minutes=36)],commit=True)
        assistant_plan.process(before,[action],commit=True,expected=preview)
        self.assertEqual(planner.report(day)["工作已登记分钟"],18)
