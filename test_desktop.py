"""Native GUI smoke tests. No visible window, account or user settings required."""
from datetime import datetime
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

import planner


@skipUnless(sys.platform == "win32", "Windows desktop integration")
class Desktop(TestCase):
    @classmethod
    def setUpClass(cls):
        import app
        cls.ui = app
        cls.qt = app.QApplication.instance() or app.QApplication(["EveryTime-tests"])
        cls.qt.setQuitOnLastWindowClosed(False)

    def wait_for(self, test):
        import time
        for _ in range(400):
            self.qt.processEvents()
            time.sleep(.015)
            if test():
                return
        self.fail("UI refresh timeout")

    def setUp(self):
        app = self.ui
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(planner,"DB",folder/"demo.db"))
        self.enterContext(patch.object(planner,"local_now",return_value=datetime(2026,12,20,14,tzinfo=planner.LOCAL)))
        self.enterContext(patch.object(app, "QSettings", return_value=app.QSettings(str(folder/"ui.ini"),app.QSettings.IniFormat)))
        planner.initialize()
        self.day=planner.today()
        self.w=app.Window()
        self.w.setAttribute(app.Qt.WA_DontShowOnScreen)
        self.w.desk.setAttribute(app.Qt.WA_DontShowOnScreen)
        self.w.desk.effect=None
        self.w.open_desk()
        self.wait_for(lambda:self.w.data is not None)
        self.w.timer.stop()

    def tearDown(self):
        self.w.timer.stop()
        self.wait_for(lambda:not self.w.jobs)
        self.w.close()
        self.w.pool.waitForDone()
        self.w.assistant.shutdown()
        self.w.desk.deleteLater()
        self.w.deleteLater()
        self.qt.processEvents()

    def test_preview_revise_commit_and_start(self):
        w,app=self.w,self.ui
        planner.adjust(self.day,600,windows="09:00-12:00,13:00-20:00")
        planner.save_task(self.day,dict(title="公司交付",spent=240,estimate=360,progress=75,
                                        deadline="18:00",project="公司项目",stage="精剪"))
        for name,amount,floor in [("学习",60,45),("开发",90,0),("锻炼",45,45),("生活",75,0)]:
            planner.save_task(self.day,dict(title=name,estimate=amount,protect=floor))
        w.loaded(planner.snapshot(self.day),"")
        self.assertIn("公司交付",w.desk.hint.text())
        w.desk.restore(w.board)
        modal = app.ReplanForm(w,True)
        modal.title.setText("紧急改片")
        self.assertEqual(modal.duration.value(),0)
        modal.duration.setValue(120)
        modal.yesButton.click()
        self.assertIn("待协调",modal.preview.toPlainText())
        self.assertEqual(w.data,planner.snapshot(self.day))
        modal.duration.setValue(90)
        self.assertIsNone(modal.expected)
        modal.duration.setValue(120)
        modal.yesButton.click()
        self.assertIn("14:00–16:00",modal.preview.toPlainText())
        modal.yesButton.click()
        self.wait_for(lambda:modal.result()==1)
        w.submit(lambda: app.assistant_plan.process(modal.before,[modal.action],commit=True,expected=modal.expected), w.saved)
        self.wait_for(lambda:len(w.data["tasks"])==6)
        w.open_desk()
        self.assertIn("紧急改片",w.desk.hint.text())
        w.desk.start_now.click()
        self.wait_for(lambda:w.data["tasks"][0]["state"]=="进行中")
        self.assertEqual((w.data["shortage"],w.data["lost"]),(120,0))
        w.desk.restore(w.projects)
        self.wait_for(lambda:w.projects.widget() is not None)
        w.switchTo(w.review)
        self.wait_for(lambda:w.review.widget() is not None)
        self.assertTrue(w.agenda.widget())
        w.switchTo(w.board)
        form=app.TaskForm(w.data["tasks"][0],w)
        form.deadline.setText("27:00")
        self.assertFalse(form.validate())
        form.deadline.setText("17:00")
        self.assertTrue(form.validate())
        self.assertEqual(w.data,planner.snapshot(self.day))

    def test_checklist_entry_cancel_confirm_and_undo(self):
        import timeline
        from PySide6.QtTest import QTest
        w,app=self.w,self.ui
        form=app.TaskForm(None,w)
        self.assertTrue(form.estimate.isHidden())
        form.name.setText("样片")
        form.steps.setPlainText("剪辑\n\n导出")
        self.assertTrue(form.validate())
        self.assertFalse(planner.snapshot(self.day)["tasks"])
        key = form.save_job()()
        w.expanded.add(key)
        w.loaded(planner.snapshot(self.day),"")
        self.assertEqual(w.data["tasks"][0]["estimate"],0)

        def click(surface):
            cards = surface.findChildren(timeline.TaskCard)
            card = next(c for c in cards if c.isVisible())
            check = card.findChildren(timeline.StepCheck)[0]
            check.click()
            window = surface.window()
            self.wait_for(lambda:any(t.isVisible() for t in window.findChildren(timeline.StepTime)))
            return next(t for t in window.findChildren(timeline.StepTime) if t.isVisible())

        popup=click(w.desk)
        self.assertFalse(popup.confirm.isEnabled())
        popup.entry.setText("20")
        popup.cancel.click()
        self.assertEqual(planner.snapshot(self.day)["spent"],0)
        self.assertEqual(planner.snapshot(self.day)["tasks"][0]["progress"],0)
        popup=click(w.desk)
        popup.entry.setText("0")
        self.assertFalse(popup.confirm.isEnabled())
        popup.entry.setText("1441")
        self.assertFalse(popup.confirm.isEnabled())
        popup.entry.setText("25")
        QTest.keyClick(popup.entry,app.Qt.Key_Return)
        self.wait_for(lambda:w.data["spent"]==25)
        self.assertEqual(w.data["tasks"][0]["progress"],50)
        w.desk.restore(w.board)
        self.wait_for(lambda:w.board.isVisible())
        click(w.board).confirm.click()
        self.wait_for(lambda:w.data["spent"]==0)
        self.assertEqual(w.data["tasks"][0]["progress"],0)

    def test_codex_only_and_schedule_copy(self):
        w,app=self.w,self.ui
        with patch.object(app.codex_client, "logged_in", return_value=True):
            w.desk.restore(w.assistant)
            self.wait_for(lambda:w.assistant.login.text()=="检查登录")
        self.assertFalse(w.assistant.findChildren(app.ComboBox))
        self.assertFalse(w.assistant.online.isChecked())
        self.assertTrue(w.assistant.attach.isChecked())
        dialog=app.ReportSetup(w)
        self.assertIn("北京时间 08:00",dialog.preview.toPlainText())
        dialog.time.setTime(app.QTime(9,30))
        dialog.time.timeChanged.emit(dialog.time.getTime())
        self.assertIn("北京时间 09:30",dialog.preview.toPlainText())
        dialog.deleteLater()

    def test_review_report_button(self):
        w,app=self.w,self.ui
        w.desk.restore(w.review)
        def find_button(text):
            return next((b for b in w.review.findChildren(app.PushButton) if b.text()==text and b.isVisible()), None)
        self.wait_for(lambda:find_button("Codex 生成日报") is not None)
        with patch.object(app.codex_client.Codex, "ask", return_value=("Codex","当日工作摘要")):
            find_button("Codex 生成日报").click()
            self.wait_for(lambda:find_button("Codex 重新生成") is not None)
        self.assertEqual(planner.review(self.day)["report"]["body"],"当日工作摘要")
        self.assertFalse(w.data["tasks"])

    def test_assistant_edit_and_veto(self):
        w,app=self.w,self.ui
        w.desk.restore(w.assistant)
        before=w.data
        action=[dict(op="budget",minutes=90)]
        preview=app.assistant_plan.process(before,action)
        result=(before,"安排90分钟",("测试模型","先设预算",action,preview),[],True)
        w.assistant.result(result,"")
        self.assertTrue(w.assistant.apply.isEnabled())
        w.assistant.input.setPlainText("改成60分钟")
        self.assertFalse(w.assistant.apply.isEnabled())
        w.assistant.result(result,"")
        w.assistant.discard.click()
        self.assertFalse(w.assistant.apply.isEnabled())
        self.assertEqual(before,planner.snapshot(self.day))
