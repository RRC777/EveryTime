"""Acceptance and edge cases. All records live in disposable SQLite files."""
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import planner
import scheduling
import assistant_plan as ai


class DayCase(TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(planner, "DB", Path(folder)/"day.db"))
        self.time = self.enterContext(patch.object(planner, "local_now"))
        self.at(14)
        planner.initialize()
        self.day = planner.today()
        planner.adjust(self.day, 600, windows="09:00-12:00,13:00-20:00")

    def at(self, hour, minute=0):
        self.time.return_value = datetime(2026, 12, 20, hour, minute, tzinfo=planner.LOCAL)

    def add(self, title, **fields):
        return planner.save_task(self.day, dict(title=title, **fields))

    def snapshot(self):
        return planner.snapshot(self.day)

    def assert_safe(self, d):
        cursor = scheduling.minute(d["as_of"], end=True)
        total = 0
        assigned = {}
        tasks = {t["id"]: t for t in d["tasks"]}
        for slot in d["plan"]:
            k = slot["id"]
            self.assertEqual(slot["assigned"] + slot["deferred"], slot["need"])
            self.assertEqual(sum(b-a for a,b in slot["spans"]),slot["assigned"])
            if slot["assigned"]:
                self.assertFalse(slot["blocked"])
                for parent in tasks[k]["depends"]:
                    if parent in tasks and tasks[parent]["progress"] < 100:
                        self.assertEqual(assigned[parent],tasks[parent]["left"])
            for a,b in slot["spans"]:
                self.assertTrue(cursor <= a < b <= 1440)
                self.assertTrue(any(i<=a<b<=j for i,j in scheduling.windows(d["windows"])))
                cursor=b
            total += slot["assigned"]
            assigned[k] = slot["assigned"]
        self.assertEqual(total + d["free"],d["capacity"])
        self.assertLessEqual(total,d["horizon"])
        if d["budget"] is not None:
            self.assertLessEqual(total,max(0,d["budget"]-d["lost"]-d["spent"]))


class Core(DayCase):
    def test_split_windows_and_unlogged_time(self):
        self.at(11,30)
        self.add("剪辑",estimate=180,spent=60,progress=50)
        d = self.snapshot()
        self.assertEqual(d["available"],450)
        self.assertEqual(d["plan"][0]["time"],"11:30–12:00、13:00–14:00")
        self.assertEqual(d["action"]["duration"],30)
        self.assert_safe(d)
        self.at(12,50)
        self.assertFalse(self.snapshot()["action"]["now"])
        self.at(19,58)
        self.assertEqual(self.snapshot()["capacity"],2)
        self.at(20)
        self.assertIsNone(self.snapshot()["action"])

    def test_midnight_and_zero_budget(self):
        planner.adjust(self.day,90,windows="")
        self.at(22,38)
        self.add("导出",estimate=90)
        d = self.snapshot()
        self.assertEqual(d["available"],82)
        self.assertEqual(d["shortage"],8)
        self.assert_safe(d)
        planner.adjust(self.day,0)
        self.assertIsNone(self.snapshot()["action"])

    def test_share_independent_of_progress(self):
        k = self.add("AI",share=20,spent=65,progress=25)
        d = self.snapshot()
        self.assertEqual((d["estimate"],d["remaining"],d["spent"]),(120,90,65))
        planner.adjust(self.day,300)
        self.assertEqual(self.snapshot()["remaining"],45)
        planner.save_task(self.day, dict(remaining=70,spent=80),k)
        self.assertEqual(self.snapshot()["remaining"],70)
        self.add("其他",share=90)
        self.assertIn("110%","".join(self.snapshot()["warnings"]))

    def test_dependencies_phases(self):
        a=self.add("剪辑",project="广告",stage="粗剪",priority="可延后",estimate=30)
        b=self.add("交片",project="广告",stage="交付",depends=[a],deadline="15:00",estimate=30)
        self.add("其他",priority="优先",estimate=30)
        d = self.snapshot()
        self.assertEqual([s["id"] for s in d["plan"][:2]],[a,b])
        self.assert_safe(d)
        with self.assertRaisesRegex(ValueError,"循环"):
            planner.save_task(self.day,dict(depends=[b]),a)
        with self.assertRaisesRegex(ValueError,"先完成"):
            planner.save_task(self.day,dict(state="进行中"),b)
        planner.save_task(self.day,dict(state="受阻",blocker="等原片"),a)
        d = self.snapshot()
        self.assertEqual(d["action"]["title"],"其他")
        self.assertEqual([s["assigned"] for s in d["plan"]],[30,0,0])
        planner.save_task(self.day,dict(state="已完成"),a)
        d = self.snapshot()
        self.assertEqual(d["projects"][0]["current"],["交付"])
        self.assertEqual(d["projects"][0]["progress"],50)
        self.assertEqual(d["action"]["id"],b)

    def test_partial_prerequisite_and_deadline(self):
        k=self.add("调色",estimate=120)
        planner.save_step(self.day,k,title="预调",planned=True)
        planner.save_step(self.day,k,title="精调",planned=False)
        self.add("上传",depends=[k],deadline="15:00",estimate=30)
        d=self.snapshot()
        self.assertEqual(d["action"]["title"],"预调")
        self.assertEqual(d["plan"][1]["assigned"],0)
        self.assertIn("截止前不足",d["plan"][1]["risk"])

    def test_invalid_changes(self):
        for spans in ("08:00-12:00,11:00-13:00","22:00-02:00","18:65-19:00"):
            with self.assertRaises(ValueError):
                planner.adjust(self.day,200,windows=spans)
        for invalid in (dict(share=101),dict(depends=[888]),dict(deadline="25:00"),dict(protect=-1)):
            with self.assertRaises(ValueError):
                self.add("无效",**invalid)
        self.assertEqual(self.snapshot()["budget"],600)
        self.assertEqual(self.snapshot()["tasks"],[])


class Replanning(DayCase):
    rush = [dict(op="rush",title="客户紧急改片",estimate=120,deadline="")]

    def seed(self):
        company=self.add("公司交付",project="公司广告片",stage="精剪",estimate=360,spent=240,
                         progress=75,priority="优先",deadline="18:00",state="进行中")
        self.add("AI学习",share=10,protect=45)
        self.add("个人开发",estimate=90)
        self.add("锻炼",estimate=45,protect=45)
        self.add("生活事务",estimate=75,priority="可延后")
        return company

    def test_ten_hour_day(self):
        company=self.seed()
        before=self.snapshot()
        self.assert_safe(before)
        self.assertEqual((before["action"]["id"],before["shortage"]),(company,0))
        preview=ai.process(before,self.rush)
        self.assertEqual(self.snapshot(),before)
        preview_text=ai.preview_text(before,preview)
        self.assertIn("14:00–15:30 → 16:00–17:30",preview_text)
        self.assertIn("待协调 75 分钟",preview_text)
        self.assertIn("保护 45 分钟",preview_text)
        result=ai.process(before,self.rush,commit=True,expected=preview)
        self.assertEqual(result,self.snapshot())
        self.assert_safe(result)
        self.assertEqual((result["available"],result["spent"],result["lost"],result["shortage"]),(360,240,0,120))
        self.assertEqual(result["action"]["title"],"客户紧急改片")
        self.assertEqual([s["time"] for s in result["plan"]],
                         ["14:00–16:00","16:00–17:30","17:30–18:30","18:30–19:15","19:15–20:00",""])
        self.assertEqual([s["deferred"] for s in result["plan"]],[0,0,0,0,45,75])
        self.assertTrue(all(not s["risk"] for s in result["plan"]))
        self.assertEqual(result["projects"][0]["progress"],75)
        self.assertEqual(next(t for t in result["tasks"] if t["id"]==company)["deadline"],self.day+" 18:00")
        k=result["action"]["id"]
        planner.save_task(self.day,dict(state="进行中"),k)
        self.at(15)
        planner.save_task(self.day,dict(progress=50,spent=60),k)
        midway=self.snapshot()
        self.assertEqual((midway["available"],midway["plan"][0]["assigned"],midway["lost"]),(300,60,0))
        self.assert_safe(midway)
        self.at(16)
        planner.save_task(self.day,dict(progress=100,spent=120),k)
        finished=self.snapshot()
        self.assertEqual((finished["available"],finished["action"]["id"]),(240,company))
        self.assertEqual(finished["shortage"],120)
        self.assert_safe(finished)
        with self.assertRaisesRegex(ValueError,"同名"):
            planner.adjust(self.day,120,"客户紧急改片")
        self.assertEqual(self.snapshot(),finished)

    def test_rush_cannot_hide_delivery_or_protection_risk(self):
        self.add("交片",deadline="15:00",estimate=55)
        self.add("学习",estimate=60,protect=40)
        planner.adjust(self.day,180)
        after=ai.process(self.snapshot(),self.rush)
        self.assertEqual(after["action"]["title"],"交片")
        self.assertIn("先保截止",after["action"]["reason"])
        self.assertIn("保护时间还差 35","".join(after["warnings"]))
        self.assert_safe(after)
        self.at(14,30)
        self.assertIn("截止前不足，差 25","".join(self.snapshot()["warnings"]))

    def test_protect_floor_is_net_and_capped(self):
        planner.adjust(self.day,140)
        self.add("项目",estimate=240,priority="优先")
        self.add("运动",estimate=60,protect=45,spent=15,progress=25)
        d=self.snapshot()
        self.assertEqual([s["assigned"] for s in d["plan"]],[95,30])
        self.assert_safe(d)

    def test_history_actions_and_time_drift(self):
        self.seed()
        original=self.snapshot()
        proposal=ai.process(original,self.rush)
        self.at(14,1)
        with self.assertRaisesRegex(ValueError,"重新预览"):
            ai.process(original,self.rush,commit=True,expected=proposal)
        self.assertTrue(planner.same_records(original,self.snapshot()))
        historical=planner.snapshot("2026-12-19")
        with self.assertRaisesRegex(ValueError,"历史"):
            ai.process(historical,self.rush,commit=True)
        self.assertFalse(planner.snapshot("2026-12-19")["events"])

    def test_prohibit_duplicate_and_goal_override(self):
        k=self.add("英语",protect=30)
        original=self.snapshot()
        for actions in ([dict(op="protect",id=k,minutes=20)], [dict(op="share",id=k,percent=5)],
                        [dict(op="deadline",id=k,deadline="16:00")],
                        self.rush+[dict(op="interrupt",minutes=120,reason="改片")],
                        self.rush+[dict(op="spent",id=k,minutes=120)]):
            with self.assertRaises(ValueError):
                ai.process(original,actions,commit=True)
        self.assertEqual(self.snapshot(),original)
        planner.adjust(self.day,20,"电话")
        with self.assertRaises(ValueError):
            planner.adjust(self.day,20," 电 话 ")
        with self.assertRaises(ValueError):
            self.add("电话")
        self.assertEqual(self.snapshot()["lost"],20)

    def test_ai_cannot_unplan_a_protected_step(self):
        k=self.add("锻炼",protect=30)
        step=planner.save_step(self.day,k,title="投篮",planned=True)
        original=self.snapshot()
        with self.assertRaisesRegex(ValueError,"长期目标"):
            ai.process(original,[dict(op="step",id=k,step_id=step,planned=False,done=False)],commit=True)
        self.assertEqual(self.snapshot(),original)

    def test_ai_can_build_new_goal_and_window(self):
        actions=[dict(op="arrange",title="学习",estimate=30,priority="常规",project="进修",
                      stage="入门",share=25,protect=20,urgent=False,deadline=""),
                 dict(op="windows",minutes=180,spans="14:00-17:00")]
        after=ai.process(self.snapshot(),actions,commit=True)
        self.assertEqual(after["tasks"][0]["estimate"],45)
        self.assertEqual(after["tasks"][0]["long_term"],1)
        self.assertIn("进修",ai.context(after))
        self.assert_safe(after)

    def test_rush_with_later_deadline_and_slack(self):
        self.add("交片",deadline="18:00",estimate=90,spent=240,remaining=90)
        d=ai.process(self.snapshot(),[dict(self.rush[0],deadline="19:00")])
        self.assertEqual(d["action"]["title"],"客户紧急改片")
        self.assert_safe(d)
        self.assertFalse(d["warnings"])

    def test_reuse_budget_and_goal_is_opt_in_and_atomic(self):
        prev="2026-12-19"
        planner.adjust(prev,400,windows="10:00-20:00")
        planner.save_task(prev,dict(title="运动",spent=30,progress=100,protect=20,estimate=40))
        planner.save_task(prev,dict(title="备考",protect=20,deadline="15:00"))
        planner.save_task(prev,dict(title="仅当日"))
        previous=planner.snapshot(prev)
        template=planner.previous_routine(self.day)
        self.assertEqual([t["title"] for t in template["goals"]],["运动"])
        before=self.snapshot()
        params=(before,template["budget"],template["windows"],template["goals"])
        planner.set_routine(*params,preview=True)
        self.assertEqual(before,self.snapshot())
        planner.set_routine(*params)
        result=self.snapshot()
        self.assertEqual((result["spent"],result["progress"],result["budget"]),(0,0,400))
        self.assertEqual(result["tasks"][0]["protect"],20)
        self.assertEqual(planner.previous_routine(self.day)["goals"],[])
        self.assertEqual(previous,planner.snapshot(prev))
        with self.assertRaisesRegex(ValueError,"清单已变动"):
            planner.set_routine(*params)

class Review(DayCase):
    def test_empty_history(self):
        report=planner.review(self.day)
        self.assertEqual(report["recorded"],0)
        self.assertFalse(report["forecasts"] or report["advice"])

    def test_habits_predictions_and_day_boundaries(self):
        for i,spent in enumerate([10,30,31,35,180],15):
            day=f"2026-12-{i}"
            planner.adjust(day,120)
            planner.adjust(day,15,"额外占用")
            planner.save_task(day,dict(title="剪辑",project="广告",spent=spent,progress=100,estimate=25))
            planner.save_task(day,dict(title="英语",spent=10,protect=20))
        planner.save_task("2026-12-19",dict(title="剪辑",project="其他",spent=600,progress=100))
        self.add("剪辑",project="广告",spent=0,progress=100)
        self.add("受阻项",state="受阻",blocker="等待审片",spent=5)
        planner.save_task("2026-12-21",dict(title="剪辑",project="广告",spent=90,progress=100))
        before=self.snapshot()
        report=planner.review(self.day,7)
        self.assertEqual(report["forecasts"],[dict(project="广告",title="剪辑",minutes=31,low=10,high=180,count=5)])
        self.assertIn("等待审片","".join(report["daily"]))
        self.assertIn("英语","".join(report["advice"]))
        self.assertIn("15 分钟","".join(report["advice"]))
        self.assertEqual((report["spent"],report["growth"],report["lost"]),(941,50,75))
        self.assertEqual(planner.review("2026-12-18")["forecasts"],[])
        self.assertEqual(planner.review(self.day,5)["forecasts"],[])
        self.assertEqual(self.snapshot(),before)

    def test_summary_preserves_history(self):
        prev="2026-12-19"
        planner.adjust(prev,100)
        k=planner.save_task(prev,dict(project="A",title="脚本",share=50,spent=40,progress=100))
        before=planner.snapshot(prev)
        self.add("剪辑",project="A",estimate=50,depends=[k])
        self.assertEqual(self.snapshot()["projects"][0]["progress"],50)
        self.assertEqual(planner.review(self.day)["spent"],40)
        self.assertEqual(planner.snapshot(prev),before)
        self.assertIsNone(before["action"])


class Migration(DayCase):
    def test_legacy_schema_migrates_twice(self):
        legacy=planner.DB.with_name("legacy.db")
        with patch.object(planner,"DB",legacy):
            with planner.transaction() as db:
                db.executescript("""
                    CREATE TABLE tasks(id INTEGER PRIMARY KEY, day TEXT NOT NULL, title TEXT NOT NULL,
                    project TEXT NOT NULL, estimate INTEGER NOT NULL, priority TEXT NOT NULL,state TEXT NOT NULL,
                    progress INTEGER NOT NULL, spent INTEGER NOT NULL, remaining INTEGER,
                    blocker TEXT NOT NULL, next_step TEXT NOT NULL,revision INTEGER NOT NULL DEFAULT 1);
                    INSERT INTO tasks VALUES(37,'2026-12-20','原任务','原项目',90,'优先','已暂停',50,45,70,'','',7);
                    CREATE TABLE days(day TEXT PRIMARY KEY,budget INTEGER);
                    INSERT INTO days VALUES ('2026-12-20',600);
                """)
            planner.initialize()
            planner.initialize()
            d=self.snapshot()
            t=d["tasks"][0]
            self.assertEqual((t["id"],t["revision"],t["spent"],t["left"],d["budget"]),(37,7,45,70,600))
            self.assertEqual(t["depends"],[])
            self.assertEqual(t["deadline"],"")
