"""EveryTime's update prompt. Network and ZIP work never run on the Qt thread."""
from datetime import date
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from threading import Event, Thread

from PySide6.QtCore import QObject, Qt, QTimer, Signal, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication
from qfluentwidgets import (BodyLabel, CaptionLabel, CheckBox, InfoBar, MessageBoxBase,
                            PlainTextEdit, ProgressBar, SubtitleLabel)

import updater


class UpdateDialog(MessageBoxBase):
    def __init__(self, manager):
        super().__init__(manager.owner)
        self.manager = manager
        self.widget.setMinimumWidth(450)
        self.viewLayout.addWidget(SubtitleLabel("软件更新"))
        self.viewLayout.addWidget(CaptionLabel(f"EveryTime  ·  当前版本 {updater.VERSION}  ·  Windows x64"))
        self.status = BodyLabel()
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        self.viewLayout.addWidget(self.status)
        self.notes = PlainTextEdit()
        self.notes.setReadOnly(True)
        self.notes.setFixedHeight(118)
        self.viewLayout.addWidget(self.notes)
        self.progress = ProgressBar(useAni=False)
        self.viewLayout.addWidget(self.progress)
        auto = CheckBox("每天自动检查一次，安装前询问我")
        auto.setChecked(manager.auto())
        auto.toggled.connect(lambda on: manager.owner.settings.setValue("updates/auto", on))
        auto.setVisible(manager.frozen)
        self.viewLayout.addWidget(auto)
        self.refresh()

    def refresh(self):
        m = self.manager
        self.status.setText(m.message)
        self.notes.setVisible(bool(m.release))
        self.notes.setPlainText(m.release.notes if m.release else "")
        self.progress.setVisible(m.busy == "download")
        self.progress.setValue(m.percent)
        self.cancelButton.setText("取消下载" if m.busy == "download" else "关闭")
        self.yesButton.setEnabled(not m.busy)
        action = "重新检查"
        if m.folder:
            action = "重启并安装"
        elif m.release:
            action = "下载更新" if m.frozen else "查看发布页"
        self.yesButton.setText(action)

    def validate(self):
        m = self.manager
        if m.folder:
            return m.restart()
        if m.release and not m.frozen:
            QDesktopServices.openUrl(QUrl(m.base + "/releases/latest"))
            return True
        if m.release:
            m.download()
        else:
            m.check()
        return False


class Updates(QObject):
    finished = Signal(object, str)
    progress = Signal(int)

    def __init__(self, owner):
        super().__init__(owner)
        self.owner = owner
        self.frozen = getattr(sys, "frozen", False)
        self.dialog = self.release = self.folder = None
        self.base = self.message = self.busy = ""
        self.percent = 0
        self.stopped = Event()
        self.finished.connect(self.done, Qt.QueuedConnection)
        self.progress.connect(self.advance, Qt.QueuedConnection)
        QApplication.instance().aboutToQuit.connect(self.stopped.set)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.background)
        if self.frozen:
            self.timer.start(3600 * 1000)
            QTimer.singleShot(8000, self, self.background)

    def auto(self):
        return self.owner.settings.value("updates/auto", True, type=bool)

    def background(self):
        if (self.auto() and not self.busy and not self.release and not self.dialog
                and self.owner.settings.value("updates/last") != date.today().isoformat()):
            self.check()

    def open(self):
        if self.dialog:
            return
        if self.owner.desk.isVisible():
            self.owner.desk.restore(self.owner.board)
        if not self.busy and not self.release:
            self.check()
        dialog = self.dialog = UpdateDialog(self)
        dialog.exec()
        if self.busy == "download":
            self.stopped.set()
        self.dialog = None
        dialog.deleteLater()

    def work(self, kind, message, fn):
        self.busy, self.message = kind, message
        self.stopped.clear()
        self.refresh()
        def run():
            try:
                result, error = fn(), ""
            except Exception as exc:
                result, error = None, str(exc) or "更新失败，请重试。"
            try:
                self.finished.emit(result, error)
            except RuntimeError:
                pass
        Thread(target=run, daemon=True).start()

    def check(self):
        def query():
            base = updater.channel()
            return base, *updater.check(base)
        self.work("check", "正在检查新版本…", query)

    def download(self):
        self.percent = 0
        self.work("download", "正在下载并校验更新包…", lambda: updater.stage(
            updater.ROOT, self.base, self.raw, self.progress.emit, self.stopped))

    def refresh(self):
        if self.dialog:
            self.dialog.refresh()

    def advance(self, percent):
        self.percent = percent
        if self.dialog:
            self.dialog.progress.setValue(percent)

    def done(self, result, error):
        kind, self.busy = self.busy, ""
        if error:
            self.message = error
        elif kind == "check":
            self.owner.settings.setValue("updates/last", date.today().isoformat())
            self.base, release, self.raw = result
            if release.newer:
                self.release = release
                self.message = f"发现新版 {release.version}  ·  {release.size/1024**2:.1f} MB"
                if not self.dialog:
                    self.notify("有新版本 " + release.version, "请在「检查更新」中下载安装。")
            else:
                self.message = "已是最新版本。"
        elif self.stopped.is_set():
            shutil.rmtree(result, ignore_errors=True)
            self.message = "下载已取消。"
        else:
            self.folder = result
            self.message = "更新包验证通过。重启将清空临时对话，请先保存需要的内容。清单和日报会保留。"
        self.refresh()

    def notify(self, title, message):
        window = self.owner.desk if self.owner.desk.isVisible() else self.owner
        InfoBar.info(title, message, parent=window, duration=7000)

    def restart(self):
        w = self.owner
        if w.assistant.busy or w.report_request or w.assistant.authorizing or w.jobs or w.assistant.pending:
            self.message = "请先完成当前操作、处理未采纳的方案，再重试。"
            self.refresh()
            return False
        try:
            subprocess.Popen([str(self.folder / "apply.exe"), "--apply", str(os.getpid())],
                             cwd=self.folder, env=dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1"))
        except OSError as exc:
            self.message = f"无法启动更新程序。{exc}"
            self.refresh()
            return False
        QTimer.singleShot(0, QApplication.instance().quit)
        return True

    def loaded(self):
        if not self.frozen or len(sys.argv) != 3 or not re.fullmatch(r"\.et-update-[a-z0-9_]+", sys.argv[2]):
            return
        folder = updater.ROOT / sys.argv[2]
        if not folder.is_dir() or folder.is_symlink() or folder.is_junction():
            return
        if sys.argv[1] == "--update-start":
            (folder / "ready").write_text(updater.VERSION, encoding="ascii")
            self.notify("更新成功", "当前版本 " + updater.VERSION)
        elif sys.argv[1] == "--update-failed":
            self.notify("本次更新未完成", "已重新打开原版本，请关闭其他实例后重试。")
