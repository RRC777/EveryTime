import sys
from functools import partial

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal, QTimer, Qt, QDate, QTime, QSettings, QLocale
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QApplication, QWidget, QVBoxLayout, QHBoxLayout,
                               QGridLayout, QLayout)
from qfluentwidgets import (FluentWindow, FluentIcon as Icon, NavigationItemPosition,
                            Theme, setTheme, setThemeColor, isDarkTheme, FluentTranslator,
                            ScrollArea, CardWidget, BodyLabel, StrongBodyLabel, CaptionLabel,
                            SubtitleLabel, TitleLabel, PushButton, PrimaryPushButton,
                            MessageBoxBase, LineEdit, CheckBox, PlainTextEdit,
                            SpinBox, ComboBox, CalendarPicker, TimePicker, InfoBar, IconWidget)
import planner
import report_bridge
from update_ui import Updates
import scheduling
import assistant_plan
import codex_client
from sticky_note import DeskList
from assistant_ui import AssistantPage
from timeline import ACCENT, CANVAS, MUTED, NoteCard, TaskCard, caption, color, minutes, rail, step_list_input


def label(text, kind=BodyLabel, muted=False):
    w = kind(str(text))
    w.setTextFormat(Qt.PlainText)
    w.setWordWrap(True)
    if muted:
        w.setTextColor(*MUTED)
    return w


def button(text, icon, callback, primary=False):
    w = (PrimaryPushButton if primary else PushButton)(icon, text)
    w.clicked.connect(lambda checked=False: callback())
    return w


def column(widget, margin=16, gap=8):
    box = QVBoxLayout(widget)
    box.setContentsMargins(margin, margin, margin, margin)
    box.setSpacing(gap)
    return box


def header(layout, title, *controls):
    row = QHBoxLayout()
    row.addWidget(label(title, SubtitleLabel), 1)
    for control in controls:
        row.addWidget(control)
    layout.addLayout(row)


def number(value, low=0, high=99999):
    w = SpinBox()
    w.setRange(low, high)
    w.setValue(value)
    return w


def select(items, value):
    w = ComboBox()
    w.addItems(list(items))
    w.setCurrentText(value)
    return w


class Form(MessageBoxBase):
    def __init__(self, title, parent):
        super().__init__(parent)
        self.viewLayout.addWidget(label(title, SubtitleLabel))
        self.fields = QWidget()
        self.fields.setObjectName("fields")
        self.fields.setStyleSheet("QWidget#fields {background:transparent}")
        self.grid = QGridLayout(self.fields)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(8)
        self.field_scroll = ScrollArea()
        self.field_scroll.enableTransparentBackground()
        self.field_scroll.setWidgetResizable(True)
        self.field_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.field_scroll.setWidget(self.fields)
        self.viewLayout.addWidget(self.field_scroll)
        self.widget.setMinimumWidth(400)
        self.feedback = label("", CaptionLabel)
        self.feedback.setTextColor("#a44712", "#ffbf87")
        self.feedback.hide()
        self.viewLayout.addWidget(self.feedback)
        self.preflight = None
        self.yesButton.setText("保存")
        self.cancelButton.setText("取消")

    def validate(self):
        if self.preflight:
            try:
                return self.preflight()
            except ValueError as exc:
                self.feedback.setText(str(exc))
                self.feedback.show()
                return False
        return True

    def field(self, row, col, text, control, width=1):
        self.grid.addWidget(label(text, CaptionLabel, True), row * 2, col, 1, width)
        self.grid.addWidget(control, row * 2 + 1, col, 1, width)
        return control

    def showEvent(self, event):
        self.fit_fields()
        super().showEvent(event)

    def fit_fields(self):
        self.grid.invalidate()
        self.field_scroll.setFixedHeight(min(self.fields.sizeHint().height() + 4,
                                             max(140, self.parentWidget().height() - 210)))

    def line(self, row, text, value, hint=""):
        w = LineEdit()
        w.setText(value)
        w.setPlaceholderText(hint)
        return self.field(row, 0, text, w, 2)


class ReportSetup(MessageBoxBase):
    def __init__(self, parent):
        super().__init__(parent)
        self.widget.setMinimumWidth(500)
        self.viewLayout.addWidget(label("在自己的 Codex 中设置日报", SubtitleLabel))
        line = QHBoxLayout()
        line.addWidget(label("每天发送时间 · 北京时间"))
        self.time = TimePicker()
        self.time.setTime(QTime(8, 0))
        line.addWidget(self.time)
        self.viewLayout.addLayout(line)
        self.viewLayout.addWidget(label("复制后，粘贴到你希望接收日报的 Codex 桌面对话并发送。"
                                        "以 Codex 确认启用为准。每天汇总前一天的工作，包含未完成项。"))
        self.preview = PlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setFixedHeight(max(100, min(195, parent.height()-410)))
        self.viewLayout.addWidget(self.preview)
        self.viewLayout.addWidget(label("指令只包含本机程序路径和日报规则。运行时需要电脑唤醒，Codex 已登录并可联网。"
                                        "移动程序后，请在原对话中更新计划。", CaptionLabel, True))
        self.yesButton.setText("复制设置指令")
        self.cancelButton.setText("关闭")
        self.time.timeChanged.connect(self.update_preview)
        self.update_preview()

    def update_preview(self):
        self.preview.setPlainText(report_bridge.setup_prompt(self.time.getTime().toString("HH:mm")))


class TaskForm(Form):
    def __init__(self, task, parent):
        super().__init__("更新任务" if task else "添加任务", parent)
        t = task or planner.FIELDS
        self.widget.setMinimumWidth(500)
        self.data = parent.data
        self.task = task
        self.preflight = self.preview_edit
        self.name = self.line(0, "任务名称", t["title"], "这一步要交付什么？")
        self.project = self.field(1, 0, "项目（选填）", LineEdit())
        self.project.setText(t["project"])
        self.project.setPlaceholderText("同名项目跨日汇总")
        self.stage = self.field(1, 1, "阶段（选填）", LineEdit())
        self.stage.setText(t["stage"])
        self.stage.setPlaceholderText("如 粗剪、精剪、交付")
        if not task:
            self.steps = self.field(2, 0, "拆解步骤 · 完成时再记用时", step_list_input(), 2)
        self.priority = self.field(3, 1, "重要性", select(planner.PRIORITIES, t["priority"]))
        self.state = self.field(3, 0, "状态", select(planner.STATES, t["state"]))
        self.progress = self.field(4 if task else 14, 0, "完成比例（%）", number(t["progress"], 0, 100))
        self.timed = sum(s["minutes"] or 0 for s in t.get("steps", []))
        self.spent = self.field(4 if task else 14, 1, "步骤以外的用时（分钟）" if t.get("steps") else "实际用时（分钟）",
                                number(t["spent"] - self.timed))
        self.estimate = self.field(13, 0, "排期估时（可选，分钟）", number(t["estimate"]))
        self.estimate.setSpecialValueText("不预估")
        self.remaining = self.field(13, 1, "指定剩余（可选，分钟）", number(t["remaining"] or 0))
        self.remaining.setSpecialValueText("不指定")
        self.blocker = self.line(5, "卡点", t["blocker"], "缺少什么，或已经试过什么？")
        self.step = self.line(6, "下一步（选填）", t["next_step"], "写下一个可以着手的小动作")
        self.grid.itemAtPosition(10, 0).widget().setVisible(t["state"] == "受阻")
        self.blocker.setVisible(t["state"] == "受阻")
        self.deadline = self.field(7, 0, "截止（可含日期）", LineEdit())
        self.deadline.setPlaceholderText("18:00 或 2026-12-25 18:00")
        self.deadline.setText(t["deadline"])
        self.urgent = self.field(7, 1, "紧急程度", select(("普通", "紧急", "紧急插单"),
                                   "紧急插单" if t["rush"] else "紧急" if t["urgent"] else "普通"))
        self.more = PushButton("更多安排  ·  按比例 / 长期保护 / 前置任务")
        self.grid.addWidget(self.more, 16, 0, 1, 2)
        self.share = self.field(9, 0, "占全天预算（%）", number(t["share"], high=100))
        self.share.setSpecialValueText("不分配")
        self.protect = self.field(9, 1, "保底投入（含已用分钟）", number(t["protect"], high=1440))
        self.protect.setSpecialValueText("不设保底")
        self.long_term = CheckBox("长期目标")
        self.long_term.setChecked(bool(t["long_term"]))
        self.grid.addWidget(self.long_term, 20, 0, 1, 2)
        self.protect.valueChanged.connect(self.protection_changed)
        self.protection_changed(self.protect.value())
        self.share.valueChanged.connect(self.share_changed)
        self.share_changed(self.share.value())
        self.depends = self.line(11, "前置任务编号（可多选，逗号分隔）",
                                 ",".join(map(str, t.get("depends", []))), "如 2,5")
        self.choices = ComboBox()
        options = [r for r in self.data["tasks"] if r["id"] != t.get("id")]
        self.choices.addItems(["选择前置任务…"] + [f'#{r["id"]}  {r["title"][:23]}' for r in options])
        self.choices.currentIndexChanged.connect(lambda i: self.pick_parent(options[i-1]) if i else None)
        self.grid.addWidget(self.choices, 24, 0, 1, 2)
        self.more.clicked.connect(lambda: self.show_more(not self.advanced))
        self.show_more(bool(t["share"] or t["protect"] or t["long_term"] or t.get("depends")))
        self.state.currentTextChanged.connect(self.on_state)
        if task and task["steps"]:
            self.progress.setDisabled(True)
            self.progress.setToolTip("由已勾选的步骤自动计算")
            if t["progress"] == 100:
                self.state.setDisabled(True)
            else:
                self.state.setItemEnabled(self.state.findText("已完成"), False)
        self.progress.valueChanged.connect(self.on_progress)
        self.name.textChanged.connect(self.check)
        self.blocker.textChanged.connect(self.check)
        self.check()

    def preview_edit(self):
        scheduling.deadline(self.data["day"], self.deadline.text())
        if not self.task and self.steps.toPlainText().strip() and self.progress.value():
            raise ValueError("有拆解步骤时，请先保存，再逐步勾选完成。")
        return True

    def save_job(self):
        day = self.data["day"]
        if self.task:
            return partial(planner.save_task, day, self.values(), self.task["id"], self.task["revision"])
        return partial(planner.create_task, day, self.values(), self.steps.toPlainText())

    def pick_parent(self, task):
        parents = [i.strip() for i in self.depends.text().replace("，", ",").split(",") if i.strip()]
        if str(task["id"]) not in parents:
            parents.append(str(task["id"]))
            self.depends.setText(",".join(parents))
        self.choices.setCurrentIndex(0)

    def show_more(self, shown):
        self.advanced = shown
        self.more.setText("收起更多安排" if shown else "更多安排  ·  按比例 / 长期保护 / 前置任务")
        for i in range(self.grid.count()):
            if self.grid.getItemPosition(i)[0] > 16:
                self.grid.itemAt(i).widget().setVisible(shown)
        self.fit_fields()
        if self.isVisible() and shown:
            QTimer.singleShot(0, self, lambda: self.field_scroll.ensureWidgetVisible(self.choices))

    def protection_changed(self, value):
        if value:
            self.long_term.setChecked(True)
        self.long_term.setDisabled(bool(value))

    def share_changed(self, value):
        self.estimate.setDisabled(bool(value))
        if value and self.data["budget"]:
            self.estimate.setValue(max(1, (self.data["budget"] * value + 50) // 100))

    def on_progress(self, value):
        if value == 100:
            self.state.setCurrentText("已完成")
        elif self.state.currentText() == "已完成":
            self.state.setCurrentText("已暂停")

    def on_state(self, value):
        self.grid.itemAtPosition(10, 0).widget().setVisible(value == "受阻")
        self.blocker.setVisible(value == "受阻")
        if value == "已完成":
            self.progress.setValue(100)
        elif self.progress.value() == 100:
            self.progress.setValue(99)
        self.check()
        self.fit_fields()

    def check(self):
        self.yesButton.setEnabled(bool(self.name.text().strip()) and
                                  (self.state.currentText() != "受阻" or bool(self.blocker.text().strip())))

    def values(self):
        return dict(title=self.name.text(), project=self.project.text(), estimate=self.estimate.value(),
                    priority=self.priority.currentText(), state=self.state.currentText(),
                    progress=self.progress.value(), spent=self.spent.value()+self.timed,
                    remaining=self.remaining.value() or None, blocker=self.blocker.text(),
                    next_step=self.step.text(), stage=self.stage.text(), share=self.share.value(),
                    urgent=int(self.urgent.currentIndex() > 0), rush=int(self.urgent.currentIndex() == 2),
                    deadline=self.deadline.text(), long_term=int(self.long_term.isChecked()),
                    protect=self.protect.value(), depends=self.depends.text())


class ReplanForm(Form):
    def __init__(self, parent, rush):
        super().__init__("紧急插单" if rush else "登记已占用时间", parent)
        self.widget.setMinimumWidth(min(610, parent.width()-50))
        self.before = parent.data
        self.rush = rush
        self.expected = None
        self.action = None
        self.title = self.line(0, "待办任务 · 不扣实际用时" if rush else "已发生且未计入任务用时的事情",
                               "", "例如 客户临时改片" if rush else "例如 临时电话")
        self.duration = self.field(1, 0, "排期估时（可选，分钟）" if rush else "实际占用分钟",
                                   number(0, 0, 1440) if rush else number(15, 1, 1440))
        if rush:
            self.duration.setSpecialValueText("不预估")
            self.deadline = self.field(1, 1, "截止（选填）", LineEdit())
            self.deadline.setPlaceholderText("例如 17:00")
            self.deadline.textChanged.connect(self.invalidate)
        self.preview = PlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setFixedHeight(max(130,min(310,parent.height()-405)))
        self.preview.setPlaceholderText("先预览可执行的时段和受影响任务。确认前不会写入清单。")
        self.grid.addWidget(self.preview, 4, 0, 1, 2)
        self.title.textChanged.connect(self.invalidate)
        self.duration.valueChanged.connect(self.invalidate)
        self.invalidate()
        self.preflight = self.review

    def invalidate(self, *_):
        self.expected = None
        self.preview.clear()
        self.feedback.hide()
        self.yesButton.setText("预览重排")
        self.yesButton.setEnabled(bool(self.title.text().strip()))

    def review(self):
        fresh = planner.snapshot(self.before["day"])
        if fresh["day"] != self.parentWidget().day:
            raise ValueError("所选日期已变化，请重新打开。")
        if self.expected and fresh == self.before:
            return True
        self.before = fresh
        title = self.title.text().strip()
        self.action = (dict(op="rush", title=title, estimate=self.duration.value(), deadline=self.deadline.text().strip())
                       if self.rush else dict(op="interrupt", reason=title, minutes=self.duration.value()))
        updated = self.expected is not None
        self.expected = assistant_plan.process(self.before, [self.action])
        d = self.expected
        lines = []
        if not d["action"]:
            lines.append(planner.advice(d))
        if d["action"]:
            a = d["action"]
            lines.append(f'先做「{a["title"]}」  {a["start"]}–{a["end"]}  ·  {a["reason"]}')
        lines += d["warnings"]
        kept = [f'{t["title"]} {s["assigned"]} 分' for s,t in zip(d["plan"],d["tasks"])
                if t["protect"] and s["assigned"] and not s["protected_gap"]]
        if kept:
            lines.append("保留安排  ·  " + "、".join(kept))
        lines += ["", "调整前 → 调整后"] + (planner.difference(self.before, d) or ["现有时段不变"])
        if self.rush:
            lines += ["", "只加入待办。点击「开始」时才会暂停原任务。"]
        self.preview.setPlainText("\n".join(lines))
        self.feedback.setText("时间或清单有变化，已重新预览。" if updated else "可修改上方内容后再预览，取消不会保存。")
        self.feedback.show()
        self.yesButton.setText("确认重排")
        return False


class WorkerSignals(QObject):
    finished = Signal(object, str)


class Work(QRunnable):
    def __init__(self, fn):
        super().__init__()
        self.fn = fn
        self.signals = WorkerSignals()

    def run(self):
        try:
            result = self.fn()
        except Exception as error:
            self.signals.finished.emit(None, str(error))
        else:
            self.signals.finished.emit(result, "")


class Page(ScrollArea):
    def __init__(self, key):
        super().__init__()
        self.setObjectName(key)
        self.setWidgetResizable(True)
        self.setStyleSheet("QScrollArea {background:transparent; border:0}")
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

    def rebuild(self):
        previous = self.verticalScrollBar().value()
        content = QWidget()
        content.setObjectName("sheet")
        content.setStyleSheet("QWidget#sheet {background:" + color("#f7f3fa", "#261f2d") + "}")
        self.setWidget(content)
        box = column(content, 26, 16)
        box.setSizeConstraint(QLayout.SetMinAndMaxSize)
        QTimer.singleShot(0, self, lambda: self.verticalScrollBar().setValue(previous))
        return box


class Window(FluentWindow):
    def __init__(self):
        super().__init__()
        self.settings = QSettings("EveryTime", "Workspace")
        self.expanded = set()
        self.setWindowTitle("EveryTime")
        self.setWindowIcon(Icon.CHECKBOX.icon(color=QColor(ACCENT)))
        self.setMicaEffectEnabled(False)
        self.setCustomBackgroundColor(*CANVAS)
        self.resize(1020, 750)
        self.setMinimumSize(680, 560)
        self.board, self.agenda = Page("board"), Page("agenda")
        self.addSubInterface(self.board, Icon.CHECKBOX, "每日清单")
        self.addSubInterface(self.agenda, Icon.DATE_TIME, "时间安排")
        self.projects = Page("projects")
        self.addSubInterface(self.projects, Icon.FOLDER, "项目进度")
        self.assistant = AssistantPage(self)
        self.addSubInterface(self.assistant, Icon.CHAT, "计划助手")
        self.review = Page("review")
        self.period = 28
        self.addSubInterface(self.review, Icon.HISTORY, "复盘与统计")
        nav = self.navigationInterface
        nav.setExpandWidth(155)
        nav.setMinimumExpandWidth(880)
        nav.addItem("deskview", Icon.PIN, "返回便签", self.open_desk, selectable=False,
                    position=NavigationItemPosition.BOTTOM)
        nav.addItem("appearance", Icon.CONSTRACT, "切换明暗", self.change_theme, selectable=False,
                    position=NavigationItemPosition.BOTTOM)
        self.desk = DeskList(self)
        self.updates = Updates(self)
        nav.addItem("updates", Icon.UPDATE, "检查更新", self.updates.open, selectable=False,
                    position=NavigationItemPosition.BOTTOM)
        self.day = planner.today()
        self.last_today = self.day
        self.data = None
        self.loading = False
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(1)
        self.report_pool = QThreadPool(self)
        self.report_request = self.report_job = None
        QApplication.instance().aboutToQuit.connect(self.cancel_report)
        self.jobs = set()
        self.timer = QTimer(self)
        self.timer.setInterval(1500)
        self.timer.timeout.connect(self.refresh)
        self.stackedWidget.currentChanged.connect(self.page_changed)
        self.submit(planner.initialize, self.initialized)

    def submit(self, fn, callback):
        job = Work(fn)
        self.jobs.add(job)
        job.signals.finished.connect(partial(self.finished, job, callback), Qt.QueuedConnection)
        self.pool.start(job)

    def finished(self, job, callback, value, error):
        self.jobs.discard(job)
        if error:
            InfoBar.error("操作未完成", error, parent=self.desk if self.desk.isVisible() else self, duration=5000)
        callback(value, error)

    def initialized(self, _, error):
        if not error:
            if self.width() >= 880:
                self.navigationInterface.expand(False)
            self.refresh()
            self.timer.start()

    def refresh(self):
        now = planner.today()
        if self.day == self.last_today:
            self.day = now
        self.last_today = now
        if not self.loading:
            self.loading = True
            self.submit(partial(planner.snapshot, self.day), self.loaded)

    def loaded(self, data, error):
        self.loading = False
        if error:
            return
        if data["day"] != self.day:
            self.refresh()
        elif data != self.data:
            first = self.data is None
            self.data = data
            self.render()
            if first:
                self.updates.loaded()

    def render(self):
        if self.data is not None:
            self.assistant.sync(self.data)
            if self.isVisible():
                self.draw_board()
                self.draw_agenda()
                self.page_changed()
            if self.desk.isVisible() and self.data["day"] == planner.today():
                self.desk.display(self.data)

    def page_changed(self, *_):
        if self.data and self.stackedWidget.currentWidget() is self.projects:
            day = self.data["day"]
            def load():
                with planner.transaction(write=False) as con:
                    return day, planner.project_summary(con, day)
            self.submit(load, self.draw_projects)

        elif self.data and self.stackedWidget.currentWidget() is self.review:
            day, period = self.data["day"], self.period
            self.submit(lambda: (day, period, planner.review(day, period)), self.draw_review)

    def change_period(self, period):
        if period != self.period:
            self.period = period
            self.page_changed()

    def setup_report(self):
        dialog = ReportSetup(self)
        if dialog.exec():
            QApplication.clipboard().setText(dialog.preview.toPlainText())
            InfoBar.success("已复制设置指令", "请发送到自己的 Codex 对话，确认计划已启用。",
                            parent=self, duration=5000)
        dialog.deleteLater()

    def request_report(self):
        if self.report_request or self.day != self.data["day"] or self.day > planner.today():
            return
        self.report_request = codex_client.Codex(False)
        self.report_job = Work(partial(assistant_plan.generate_report, self.report_request, self.day))
        self.report_job.signals.finished.connect(self.report_finished, Qt.QueuedConnection)
        self.report_pool.start(self.report_job)
        self.page_changed()

    def cancel_report(self):
        if self.report_request:
            self.report_request.cancel()

    def report_finished(self, day, error):
        cancelled = self.report_request.cancelled.is_set()
        self.report_request = self.report_job = None
        self.page_changed()
        if cancelled:
            return
        parent = self.desk if self.desk.isVisible() else self
        if error:
            InfoBar.error("日报生成失败", error, parent=parent, duration=6000)
        else:
            self.refresh()
            InfoBar.success("日报已保存", day + " · 可在复盘与统计中查看", parent=parent, duration=2500)

    def draw_review(self, result, error):
        if error or result[:2] != (self.day,self.period):
            return
        summary = result[2]
        box = self.review.rebuild()
        self.top(box, "复盘与统计")
        d = self.data
        def section(title):
            card = NoteCard()
            card.setClickEnabled(False)
            card.unsetCursor()
            layout = column(card, 18, 9)
            if title == "工作日报":
                header(layout, title, button("设置定时日报", Icon.DATE_TIME, self.setup_report))
            else:
                layout.addWidget(label(title, SubtitleLabel))
            box.addWidget(card)
            return layout

        if d["day"] <= planner.today():
            daily = section("工作日报")
            saved = summary["report"]
            tools = QHBoxLayout()
            tools.addWidget(label(f'已登记 {minutes(d["spent"])}   ·   另计突发 {minutes(d["lost"])}', StrongBodyLabel), 1)
            if d["day"] == planner.today():
                yesterday = QDate.fromString(d["day"], "yyyy-MM-dd").addDays(-1)
                tools.addWidget(button("查看昨天", Icon.HISTORY, partial(self.switch_day, yesterday)))
            if saved:
                tools.addWidget(button("复制", Icon.COPY, lambda: QApplication.clipboard().setText(saved["body"])))
            if self.report_request:
                tools.addWidget(button("停止生成", Icon.CLOSE, self.cancel_report))
            else:
                tools.addWidget(button("Codex 重新生成" if saved else "Codex 生成日报",
                                       Icon.CHAT, self.request_report, True))
            daily.addLayout(tools)
            if self.report_request:
                daily.addWidget(caption("Codex 正在分析，可以继续使用便签。", True))
            else:
                daily.addWidget(label("生成时只向 Codex 发送所选日的工作记录。手动生成会更新此处的日报，不另发消息。", CaptionLabel, True))
            if saved:
                stamp = saved["generated_at"][:16].replace("T", " ")
                daily.addWidget(caption(stamp + ("  ·  清单已更新，可重新生成" if saved["stale"] else "  ·  已保存"), True))
                body = label(saved["body"])
                body.setTextInteractionFlags(Qt.TextSelectableByMouse)
                daily.addWidget(body)
            else:
                for line in summary["daily"]:
                    daily.addWidget(label(line))
        periods = (7,28,90)
        picker = select([f"近 {v} 天" for v in periods], f"近 {self.period} 天")
        picker.currentIndexChanged.connect(lambda i: self.change_period(periods[i]))
        header(box, f'{summary["start"]}  –  {summary["end"]}', picker)
        overview = section("实际时间分布")
        overview.addWidget(label(f'投入 {minutes(summary["spent"])}   ·   其中长期目标 {minutes(summary["growth"])}'
                                 f'   ·   额外占时 {minutes(summary["lost"])}', StrongBodyLabel))
        for project, spent in summary["projects"]:
            if spent:
                percent = round(100 * spent / summary["spent"])
                overview.addWidget(label(f"{project}    {minutes(spent)}    ·    {percent}%"))
                overview.addWidget(rail(percent))
        if not summary["spent"]:
            overview.addWidget(label("没有已登记的实际用时。可在任务中填写累计分钟。", BodyLabel, True))
        habits = section("投入习惯与下周建议")
        for line in summary["trends"] + summary["advice"] or ["还没有可用于分析的记录。"]:
            habits.addWidget(label(line))
        forecasts = section("下次用时参考")
        forecasts.addWidget(label("只统计同项目、同名、已完成且登记了用时的任务。满 5 次显示中位数，范围为最短到最长。", CaptionLabel, True))
        if not summary["forecasts"]:
            forecasts.addWidget(label("可比样本不足，完成步骤时继续登记实际用时即可。"))
        for p in summary["forecasts"]:
            forecasts.addWidget(label(f'{p["project"] or "未归项目"} / {p["title"]}   ·   {p["minutes"]} 分钟'
                                      f'   ·   {p["low"]}–{p["high"]} 分钟，共 {p["count"]} 次'))
        log = section("每日记录")
        for entry in summary["days"]:
            log.addWidget(label(f'{entry["day"]}    完成 {entry["done"]}/{entry["count"]} 项    ·    '
                                f'已用 {minutes(entry["spent"])}    ·    额外 {minutes(entry["lost"])}'
                                f'    ·    预算 {minutes(entry["budget"])}'))
        if not summary["days"]:
            log.addWidget(label("所选区间没有记录。", BodyLabel, True))
        box.addStretch()

    def draw_projects(self, result, error):
        if error or result[0] != self.day:
            return
        box = self.projects.rebuild()
        self.top(box, "项目进度")
        box.addWidget(label("截至所选日，按同名项目汇总。阶段内有未估时任务时按任务平均进度统计。", BodyLabel, True))
        if not result[1]:
            box.addWidget(label("为任务填上项目名和阶段，就能在这里跟进交付。"))
        for p in sorted(result[1], key=lambda p: (not p["current"], p["deadline"] or "9999", p["name"])):
            card = NoteCard()
            inner = column(card, 18, 9)
            header(inner, p["name"], label(f'{p["progress"]}%', SubtitleLabel))
            inner.addWidget(rail(p["progress"]))
            current = "、".join(p["current"]) or "已完成"
            inner.addWidget(label(f'{current}  ·  已完成 {p["done"]}/{p["count"]} 项  ·  累计 {minutes(p["spent"])}'
                                  + ("  ·  最近截止 " + p["deadline"] if p["deadline"] else ""), StrongBodyLabel))
            for stage in p["stages"]:
                text = f'{stage["name"]}   {stage["progress"]}%   ·   {stage["done"]}/{stage["count"]} 项'
                if stage["blocked"]:
                    text += f'   ·   受阻 {stage["blocked"]} 项'
                inner.addWidget(label(text, CaptionLabel, True))
                for t in stage["open"]:
                    item = button(f'{t["day"]}    #{t["id"]}  {t["title"][:26]}', Icon.DATE_TIME,
                                  partial(self.jump_to, t))
                    item.setToolTip(t["title"])
                    inner.addWidget(item)
            box.addWidget(card)
        box.addStretch()

    def jump_to(self, task):
        self.expanded.add(task["id"])
        self.switchTo(self.board)
        if self.day == task["day"]:
            self.render()
        else:
            self.switch_day(QDate.fromString(task["day"], "yyyy-MM-dd"))

    def change_theme(self):
        mode = "light" if isDarkTheme() else "dark"
        self.settings.setValue("theme", mode)
        setTheme(Theme.DARK if mode == "dark" else Theme.LIGHT, save=False)
        self.desk.apply_theme()
        self.render()

    def switch_day(self, value):
        self.day = value.toString("yyyy-MM-dd")
        self.refresh()

    def open_desk(self):
        self.day = planner.today()
        if self.data and self.data["day"] == self.day:
            self.desk.display(self.data)
        else:
            self.desk.display({"day": self.day, "tasks": [], "done": 0})
            if self.data:
                self.refresh()
        self.desk.show()
        self.hide()

    def top(self, box, title):
        row = QHBoxLayout()
        row.addWidget(label(title, TitleLabel), 1)
        picker = CalendarPicker()
        picker.setDateFormat("yyyy / MM / dd")
        picker.setDate(QDate.fromString(self.data["day"], "yyyy-MM-dd"))
        picker.dateChanged.connect(self.switch_day)
        row.addWidget(picker)
        box.addLayout(row)

    def overview(self):
        d = self.data
        hero = NoteCard()
        hero.setClickEnabled(False)
        hero.unsetCursor()
        content = column(hero, 20, 10)
        row = QHBoxLayout()
        a = d["action"]
        if a:
            t = next(t for t in d["tasks"] if t["id"] == a["id"])
            lead = "现在先做" if a["now"] else "下一时段"
            head = QHBoxLayout()
            head.addWidget(caption(f'{lead}    {a["start"]}–{a["end"]}   ·   {minutes(a["duration"])}', True), 1)
            if a["now"] and t["state"] != "进行中":
                head.addWidget(button("开始", Icon.PLAY, lambda: self.submit(partial(
                    planner.save_task, d["day"], {"state":"进行中"}, t["id"], t["revision"]), self.saved), True))
            else:
                head.addWidget(button("更新进度", Icon.EDIT, partial(self.edit, t)))
            content.addLayout(head)
            focus = label(a["title"], TitleLabel)
            focus.setTextColor("#8036b3", "#d2a0f3")
            content.addWidget(focus)
            detail = " / ".join(s for s in (t["project"], t["stage"], t["title"] if a["title"] != t["title"] else "") if s)
            content.addWidget(label((detail+"  ·  " if detail else "")+a["reason"], BodyLabel, True))
        else:
            content.addWidget(label(planner.advice(d), SubtitleLabel))
        if d["warnings"]:
            warning = label(d["warnings"][0] + ("  查看时间安排" if len(d["warnings"])>1 else ""), StrongBodyLabel)
            warning.setTextColor("#a44712", "#ffbf87")
            content.addWidget(warning)
        row.addWidget(label(f'整体进度   {d["progress"]}%', StrongBodyLabel), 1)
        row.addWidget(caption(f'已完成 {d["done"]}/{len(d["tasks"])} 项'))
        content.addLayout(row)
        progress = rail(d["progress"])
        progress.setToolTip("所有任务均有估时时按估时加权，否则取任务进度的平均值")
        content.addWidget(progress)
        metrics = QHBoxLayout()
        steps = [s for t in d["tasks"] for s in t["steps"]]
        for name, val in (("步骤完成", f'{sum(s["done"] for s in steps)} / {len(steps)}'),
                          ("工作用时", minutes(d["spent"])), ("另计突发", minutes(d["lost"]))):
            group = QVBoxLayout()
            group.addWidget(caption(name))
            group.addWidget(label(val, StrongBodyLabel))
            metrics.addLayout(group, 1)
        content.addLayout(metrics)
        return hero

    def draw_board(self):
        box = self.board.rebuild()
        d = self.data
        self.top(box, "每日清单")
        box.addWidget(self.overview())
        self.actions_header(box, "任务清单", button("时间预算", Icon.DATE_TIME, self.budget),
                            button("添加任务", Icon.ADD, self.edit, True))
        if not d["tasks"]:
            card = CardWidget()
            inside = column(card, 26, 10)
            icon = IconWidget(Icon.CHECKBOX)
            icon.setFixedSize(30, 30)
            inside.addWidget(icon, 0, Qt.AlignHCenter)
            inside.addWidget(label("当天还没有任务", StrongBodyLabel), 0, Qt.AlignHCenter)
            hint = label("在对话中告诉我今天的工作，或点击「添加任务」。", BodyLabel, True)
            hint.setAlignment(Qt.AlignCenter)
            inside.addWidget(hint)
            box.addWidget(card)
        for t in d["tasks"]:
            box.addWidget(TaskCard(self, self, t))
        box.addStretch()

    def actions_header(self, box, text, *buttons):
        rush = [] if self.data["past"] else [button("紧急插单", Icon.ADD, self.rush)]
        header(box, text, *buttons[:-1], *rush, buttons[-1])

    def draw_agenda(self):
        box = self.agenda.rebuild()
        d = self.data
        self.top(box, "时间安排")
        card = CardWidget()
        inside = column(card)
        if d["past"]:
            header(inside, "当日记录", button("编辑预算", Icon.EDIT, self.budget))
        else:
            self.actions_header(inside, "可用时间", button("设置预算", Icon.EDIT, self.budget),
                                button("已占用", Icon.HISTORY, self.interrupt))
        inside.addWidget(label(minutes(d["budget"] if d["past"] else d["available"]), TitleLabel))
        inside.addWidget(label(f'全天预算 {minutes(d["budget"])}   ·   工作已用 {minutes(d["spent"])}'
                               f'   ·   突发占用 {minutes(d["lost"])}', BodyLabel, True))
        if not d["past"]:
            inside.addWidget(label((d["windows"] or "00:00–24:00") + f'    ·    时段剩余 {minutes(d["horizon"])}'
                                   + f'    ·    可留缓冲 {minutes(d["free"])}', CaptionLabel, True))
            recent = next((e for e in d["events"] if e["message"].startswith("重排 · ")), None)
            if recent:
                inside.addWidget(label("上次调整记录  ·  " + recent["at"][11:16] + "（当前时段见下方）", StrongBodyLabel))
                message = "\n".join(s for s in recent["message"].splitlines() if s not in d["warnings"])
                inside.addWidget(label(message, CaptionLabel, True))
        for reason in d["warnings"]:
            line = label(reason, StrongBodyLabel)
            line.setTextColor("#a44712", "#ffbf87")
            inside.addWidget(line)
        box.addWidget(card)
        header(box, "当日未完成" if d["past"] else "接下来的安排")
        tasks = {t["id"]: t for t in d["tasks"]}
        if not d["plan"]:
            box.addWidget(label("当天没有待安排的任务。", BodyLabel, True))
        for slot in d["plan"]:
            t = tasks[slot["id"]]
            if d["past"]:
                detail = "当日未完成  ·  已登记 " + minutes(t["spent"])
            else:
                detail = (slot["time"] or ("待做" if not t["left"] else "暂未安排")) + "   ·   " + slot["reason"]
                if slot["deferred"]:
                    detail += "   ·   待协调 " + minutes(slot["deferred"])
                if slot["risk"]:
                    detail += "\n" + slot["risk"]
            if t["next_step"]:
                detail += "\n下一步  " + t["next_step"]
            box.addWidget(TaskCard(self, self, t, detail))
        header(box, "当天记录")
        for e in d["events"]:
            box.addWidget(label(e["at"][11:16] + "    " + e["message"], CaptionLabel, True))
        if not d["events"]:
            box.addWidget(label("当天还没有更新记录。", CaptionLabel, True))
        box.addStretch()

    def saved(self, _, error):
        self.refresh()
        if not error and self.isVisible():
            InfoBar.success("已保存", "清单和时间安排已同步更新", parent=self, duration=1800)

    def edit(self, task=None):
        form = TaskForm(task, self)
        def present():
            if form.exec():
                self.submit(form.save_job(), finished)
            else:
                form.deleteLater()

        def finished(value, error):
            self.saved(value, error)
            if error and self.isVisible() and self.day == form.data["day"]:
                form.feedback.setText(error)
                form.feedback.show()
                present()
            else:
                form.deleteLater()

        present()

    def budget(self):
        d = self.data
        form = Form("每日可支配时间", self)
        form.widget.setMinimumWidth(480)
        form.viewLayout.addWidget(label("总预算含已经投入的时间。多个时段用逗号分开，留空可排到午夜。"))
        n = form.field(0, 0, "全天总分钟数", number(d["budget"] if d["budget"] is not None else 600, high=1440))
        spans = form.line(1, "可用时段（北京时）", d["windows"], "09:00-12:00,13:00-20:00")
        def example():
            spans.setText("09:00-12:00,13:00-20:00")
            n.setValue(600)
        form.grid.addWidget(button("10 小时示例", Icon.DATE_TIME, example), 1, 1)
        previous = planner.previous_routine(d["day"]) if not d["past"] else None
        choices = []
        if previous:
            def reuse():
                n.setValue(previous["budget"])
                spans.setText(previous["windows"])
            form.grid.addWidget(button("沿用 " + previous["day"] + " 的时段和预算", Icon.HISTORY, reuse),4,0,1,2)
            if previous["goals"]:
                form.grid.addWidget(label("勾选以新建长期任务，进度和已用时间从零开始。", CaptionLabel, True),5,0,1,2)
                for i,t in enumerate(previous["goals"]):
                    duration = f'{t["share"]}% 预算' if t["share"] else (minutes(t["estimate"]) if t["estimate"] else "按实记录")
                    check = CheckBox(f'{t["title"][:16]}  ·  {duration}  ·  保底 {t["protect"]} 分')
                    check.setToolTip(t["title"])
                    form.grid.addWidget(check,6+i,0,1,2)
                    choices.append((t,check))

        def selected():
            return [t for t,check in choices if check.isChecked()]

        def validate():
            planner.set_routine(d, n.value(), spans.text(), selected(), preview=True)
            return True
        form.preflight = validate
        if form.exec():
            self.submit(partial(planner.set_routine, d, n.value(), spans.text(), selected()), self.saved)
        form.deleteLater()

    def rush(self):
        self.replan(True)

    def interrupt(self):
        self.replan(False)

    def replan(self, rush):
        form = ReplanForm(self, rush)
        if form.exec():
            self.submit(partial(assistant_plan.process, form.before, [form.action],
                                commit=True, expected=form.expected), self.saved)
        form.deleteLater()

    def closeEvent(self, event):
        self.cancel_report()
        self.timer.stop()
        self.desk.hide()
        super().closeEvent(event)


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("EveryTime")
    locale = QLocale(QLocale.Chinese, QLocale.China)
    QLocale.setDefault(locale)
    translator = FluentTranslator(locale)
    app.installTranslator(translator)
    mode = QSettings("EveryTime", "Workspace").value("theme", "auto")
    setTheme({"light": Theme.LIGHT, "dark": Theme.DARK}.get(mode, Theme.AUTO), save=False)
    setThemeColor(ACCENT, save=False)
    w = Window()
    if "--assistant" in sys.argv:
        w.switchTo(w.assistant)
        w.show()
        w.raise_()
        w.activateWindow()
    else:
        w.open_desk()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
