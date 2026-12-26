"""Isolated tests of the account-neutral scheduled report interface."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import planner
import report_bridge


class ReportBridge(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(planner, "DB", self.root / "one.db"))

    def run_cli(self, *args, body=""):
        out = StringIO()
        with patch.object(sys, "stdin", StringIO(body)), redirect_stdout(out), redirect_stderr(StringIO()):
            report_bridge.main(list(args))
        return out.getvalue()

    def test_setup_does_not_read_user_data_or_register(self):
        with patch.object(planner, "report", side_effect=AssertionError), patch("subprocess.Popen") as popen:
            prompt = self.run_cli("setup", "--time", "09:35")
            self.assertIn("北京时间 09:35", prompt)
            self.assertIn("更新", prompt)
            self.assertNotIn(str(planner.DB), prompt)
            popen.assert_not_called()
        self.assertFalse(planner.DB.exists())
        with self.assertRaises(SystemExit):
            self.run_cli("setup", "--time", "25:01")

    def test_profile_paths_and_quoted_launcher(self):
        with patch.object(sys,"frozen",True,create=True), patch.dict(os.environ):
            os.environ.pop("EVERYTIME_DB",None)
            os.environ["LOCALAPPDATA"] = str(self.root/"one")
            first = planner.database_path()
            os.environ["LOCALAPPDATA"] = str(self.root/"two")
            self.assertNotEqual(first,planner.database_path())
            app = self.root/"O'Neil 的清单"/"EveryTime.exe"
            with patch.object(sys,"executable",str(app)):
                cmd = report_bridge.command()
                self.assertIn("O''Neil 的清单",cmd)
                self.assertTrue(cmd.endswith("EveryTimeReport.exe'"))
                self.assertNotIn(".venv",cmd)

    def test_no_database_is_not_a_blank_day(self):
        with self.assertRaises(SystemExit):
            self.run_cli("report")
        self.assertFalse(planner.DB.exists())

    def test_one_day_report_and_stale_update(self):
        planner.initialize()
        day = "2020-05-04"
        planner.create_task(day,dict(title="尚未交付"),"剪辑\n导出")
        planner.create_task("2020-05-03",dict(title="不属于本日"))
        data = json.loads(self.run_cli("--day",day,"report"))
        self.assertEqual(data["未完成任务"],1)
        self.assertNotIn("不属于本日",str(data))
        args = ("--day",day,"save-report","--version",data["记录版本"])
        before = planner.snapshot(day)
        self.run_cli(*args,body="\ufeff当日进展\n继续剪辑")
        self.assertEqual(planner.review(day)["report"]["body"],"当日进展\n继续剪辑")
        self.assertTrue(planner.same_records(before,planner.snapshot(day)))
        planner.create_task(day,dict(title="新增任务"))
        with self.assertRaises(SystemExit):
            self.run_cli(*args,body="旧版本")
        with patch.object(planner,"DB",self.root/"two.db"):
            planner.initialize()
            self.assertIsNone(planner.review(day)["report"])
            self.assertEqual(json.loads(self.run_cli("--day",day,"report"))["任务数"],0)
