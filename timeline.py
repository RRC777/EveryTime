"""Shared task cards and editors for the desktop note and workspace."""
from functools import partial

from PySide6.QtCore import Qt, QSize, QTimer, Signal, QRectF
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QIntValidator
from PySide6.QtWidgets import QWidget, QFrame, QHBoxLayout, QVBoxLayout, QLabel, QSizePolicy
from qfluentwidgets import (BodyLabel, CardWidget, CaptionLabel, CheckBox, Flyout, FlyoutViewBase,
                            FluentIcon as Icon, LineEdit, PrimaryPushButton, ProgressBar, PushButton,
                            SpinBox, StrongBodyLabel, TransparentPushButton, TransparentToolButton, PlainTextEdit,
                            isDarkTheme, setFont)

import planner

ACCENT = "#a044db"
DARK_ACCENT = "#cb92f3"
CANVAS = ("#eee8f3", "#251f2c")
MUTED = ("#706479", "#cfc3d7")


def minutes(n):
    if n is None:
        return "待设置"
    h, m = divmod(n, 60)
    return f"{h} 小时 {m} 分" if h and m else f"{h} 小时" if h else f"{m} 分"


def color(light, dark):
    return dark if isDarkTheme() else light


def tool(icon, name, fn):
    w = TransparentToolButton(icon)
    w.setFixedSize(30, 30)
    w.setIconSize(QSize(15, 15))
    w.setToolTip(name)
    w.setAccessibleName(name)
    w.clicked.connect(fn)
    return w


def badge(icon):
    w = QLabel()
    ink = color("#9646df", "#d7a8ff")
    w.setFixedSize(42, 42)
    w.setAlignment(Qt.AlignCenter)
    w.setStyleSheet("border-radius:21px; background:" + color("#eeddfb", "#574064"))
    w.setPixmap(icon.icon(color=QColor(ink)).pixmap(QSize(21, 21), w.devicePixelRatioF()))
    return w


class TitleLabel(StrongBodyLabel):
    """Keep one line in a compact task row, with the full title on hover."""
    def __init__(self, title):
        super().__init__()
        self.full_title = title
        self.setTextFormat(Qt.PlainText)
        self.setToolTip(title)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        setFont(self, 16, QFont.DemiBold)
        self.setText(title)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.setText(self.fontMetrics().elidedText(self.full_title, Qt.ElideRight, self.width()))


class StepName(TitleLabel):
    clicked = Signal()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton:
            event.accept()
            self.clicked.emit()
        else:
            super().mouseReleaseEvent(event)


class NoteCard(CardWidget):
    def __init__(self):
        super().__init__()
        self.setBorderRadius(20)
        self.setCursor(Qt.PointingHandCursor)
        self.setClickEnabled(True)

    def _normalBackgroundColor(self):
        return QColor(52, 45, 62, 201) if isDarkTheme() else QColor(255, 255, 255, 196)

    def _hoverBackgroundColor(self):
        return QColor(63, 53, 75, 224) if isDarkTheme() else QColor(255, 255, 255, 230)


def rail(value):
    container = QFrame()
    container.setFixedHeight(6)
    container.setStyleSheet("border-radius:3px;background:" + color("#e9e1ef", "#504358"))
    track = ProgressBar(useAni=False)
    track.setFixedHeight(6)
    track.setCustomBarColor(ACCENT, DARK_ACCENT)
    track.setCustomBackgroundColor(Qt.transparent, Qt.transparent)
    track.setValue(value)
    layout = QVBoxLayout(container)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.addWidget(track)
    return container


def caption(text, accent=False):
    w = CaptionLabel(text)
    w.setTextFormat(Qt.PlainText)
    w.setTextColor(*(("#8b36ba", "#d5a2f7") if accent else MUTED))
    return w


class StepCheck(CheckBox):
    """Use a round indicator for the checklist while retaining checkbox interaction."""
    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(2, (self.height()-17)/2, 17, 17)
        ink = QColor(color(ACCENT, DARK_ACCENT))
        outline = ink if self.isChecked() or self.underMouse() or self.hasFocus() else QColor(color("#bcaec6", "#94839d"))
        painter.setPen(QPen(outline, 1.3))
        painter.setBrush(ink if self.isChecked() else Qt.NoBrush)
        painter.drawEllipse(rect)
        if self.isChecked():
            Icon.ACCEPT.colored("#ffffff", "#291c30").render(painter, rect.adjusted(3,3,-3,-3))


class Editor(FlyoutViewBase):
    def __init__(self, title):
        super().__init__()
        self.setFixedWidth(280)
        self.box = QVBoxLayout(self)
        self.box.setContentsMargins(16, 14, 16, 14)
        self.box.setSpacing(9)
        self.box.addWidget(StrongBodyLabel(title))
        self.name = LineEdit()
        self.box.addWidget(self.name)

    def number(self, label, initial, minimum, maximum, suffix):
        row = QHBoxLayout()
        row.addWidget(caption(label), 1)
        control = SpinBox()
        control.setRange(minimum, maximum)
        control.setSuffix(suffix)
        control.setValue(initial)
        row.addWidget(control)
        self.box.addLayout(row)
        return control

    def present(self, owner, surface, target, mutation):
        save = PrimaryPushButton("保存")
        self.box.addWidget(save)
        save.setEnabled(bool(self.name.text().strip()))
        self.name.textChanged.connect(lambda v: save.setEnabled(bool(v.strip())))
        popup = Flyout.make(self, target, surface)

        def commit():
            if not save.isEnabled():
                return
            job = mutation()
            save.setDisabled(True)
            popup.close()
            owner.submit(job, owner.saved)

        self.name.returnPressed.connect(commit)
        save.clicked.connect(commit)
        self.name.setFocus()
        return popup


def step_list_input():
    field = PlainTextEdit()
    field.setPlaceholderText("拆解步骤（选填，每行一步）\n例如  整理素材\n          导出初稿")
    field.setAccessibleName("拆解步骤，每行一步")
    field.setFixedHeight(92)
    return field


def task_editor(owner, surface, target, day, task=None):
    form = Editor("编辑任务" if task else "添加任务")
    t = task or planner.FIELDS
    form.name.setText(t["title"])
    form.name.setPlaceholderText("任务名称")
    amount = spent = None
    if not task:
        steps = step_list_input()
        form.box.addWidget(steps)
        form.box.addWidget(caption("勾选完成时，再填写实际用时。", True))
    elif not task["steps"]:
        spent = form.number("实际用时", t["spent"], 0, 99999, " 分钟")
        amount = form.number("完成进度", t["progress"], 0, 100, "%")
    else:
        form.box.addWidget(caption("累计 " + minutes(t["spent"]) + " · 点击步骤可修改用时"))

    def mutation():
        values = dict(title=form.name.text())
        if not task:
            return partial(planner.create_task, day, values, steps.toPlainText())
        if spent is not None:
            values["spent"] = spent.value()
        if amount is not None:
            values["progress"] = amount.value()
        return partial(planner.save_task, day, values, task["id"], task["revision"])
    form.present(owner, surface, target, mutation)


def step_editor(owner, surface, target, task, step=None):
    form = Editor("编辑步骤" if step else "添加步骤")
    form.name.setPlaceholderText("写下一个可勾选的动作")
    form.name.setText(step["title"] if step else "")
    count = len(task["steps"]) + int(step is None)
    pos = form.number("顺序", step["position"] if step else count, 1, count, "")
    duration = None
    if step and step["done"]:
        duration = form.number("实际用时", step["minutes"] or 0, int(bool(step["minutes"])), 1440, " 分钟")
        if not step["minutes"]:
            duration.setSpecialValueText("未登记")
            available = task["spent"] - sum(s["minutes"] or 0 for s in task["steps"])
            form.box.addWidget(caption(f"优先从已有的 {available} 分钟中分配。" if available else "填写后将计入任务合计。"))
    planned = CheckBox("列入当天安排")
    planned.setChecked(bool(step["planned"]) if step else True)
    form.box.addWidget(planned)
    if not task["steps"]:
        form.box.addWidget(caption("添加后，总进度按已完成步骤数计算。"))
    if step:
        remove = TransparentPushButton(Icon.DELETE, "移除步骤")
        form.box.addWidget(remove)
    edit = partial(planner.save_step, task["day"], task["id"], step_id=step["id"] if step else None)

    def mutation():
        values = dict(title=form.name.text().strip(), planned=planned.isChecked(), position=pos.value())
        if step:
            if duration and duration.value():
                values["minutes"] = duration.value()
            values = {k:v for k,v in values.items() if v != step[k]}
            values["expected"] = {k:step[k] for k in values}
            values["expected"]["done"] = step["done"]
        return partial(edit, **values)
    popup = form.present(owner, surface, target, mutation)
    if step:
        def confirm_remove():
            if remove.text() == "确认移除":
                popup.close()
                owner.submit(partial(edit, remove=True, expected=step), owner.saved)
            else:
                remove.setText("确认移除")
        remove.clicked.connect(confirm_remove)


class StepTime(FlyoutViewBase):
    """Keep the check pending until an explicit confirmation."""
    def __init__(self, owner, surface, target, task, step):
        super().__init__()
        self.setFixedWidth(280)
        box = QVBoxLayout(self)
        box.setContentsMargins(16, 14, 16, 14)
        box.setSpacing(10)
        undo = bool(step["done"])
        box.addWidget(StrongBodyLabel("重新打开步骤？" if undo else "这一步用了多久？"))
        title = TitleLabel(step["title"])
        setFont(title, 13)
        box.addWidget(title)
        self.entry = LineEdit()
        self.entry.setAccessibleName("实际用时（分钟）")
        self.entry.setPlaceholderText("填写分钟数，例  25")
        self.entry.setValidator(QIntValidator(1, 1440, self.entry))
        if undo:
            self.entry.setParent(self)
            self.entry.hide()
            box.addWidget(caption(f'合计将扣除 {minutes(step["minutes"])}。' if step["minutes"]
                                  else "将同步更新任务进度。"))
        else:
            box.addWidget(self.entry)
            box.addWidget(caption("填 1–1440 的整数，回车确认。"))
        row = QHBoxLayout()
        self.cancel = PushButton("取消")
        self.confirm = PrimaryPushButton("重新打开" if undo else "记录并完成")
        row.addWidget(self.cancel)
        row.addWidget(self.confirm)
        box.addLayout(row)
        self.confirm.setEnabled(undo)
        popup = Flyout.make(self, target, surface)

        def valid():
            value = self.entry.text().strip()
            return value.isdecimal() and 1 <= int(value) <= 1440

        def save():
            if not self.confirm.isEnabled() or not undo and not valid():
                return
            self.confirm.setDisabled(True)
            job = partial(planner.save_step, task["day"], task["id"], step_id=step["id"],
                          done=not undo, minutes=None if undo else int(self.entry.text()), expected=step)
            popup.close()
            owner.submit(job, owner.saved)

        self.cancel.clicked.connect(popup.close)
        self.confirm.clicked.connect(save)
        if not undo:
            self.entry.textChanged.connect(lambda: self.confirm.setEnabled(valid()))
            self.entry.returnPressed.connect(save)
            self.entry.setFocus()


class TaskCard(NoteCard):
    def __init__(self, owner, surface, task, allocation=""):
        super().__init__()
        self.owner = owner
        self.surface = surface
        self.task = task
        self.open = task["id"] in owner.expanded
        body = QVBoxLayout(self)
        body.setContentsMargins(14, 13, 14, 13)
        body.setSpacing(9)
        row = QHBoxLayout()
        row.setSpacing(12)
        initial = QLabel(task["title"][:1].upper())
        initial.setTextFormat(Qt.PlainText)
        initial.setFixedSize(44, 44)
        initial.setAlignment(Qt.AlignCenter)
        setFont(initial, 21, QFont.DemiBold)
        initial.setStyleSheet("border-radius:22px;background:" + color("#f0ddfc", "#584067")
                              + ";color:" + color("#9944c8", "#e2b5ff"))
        row.addWidget(initial)
        info = QVBoxLayout()
        info.setSpacing(4)
        info.addWidget(TitleLabel(task["title"]))
        summary = task["state"] + " · " + ("已用 " + minutes(task["spent"]) if task["spent"] else "尚未计时")
        if task["share"]:
            summary += f' · {task["share"]}% 预算'
        if surface is owner:
            summary += f'   ·   #{task["id"]}'
        info.addWidget(caption(summary))
        flags = [task["project"], task["stage"], "紧急插单" if task["rush"] else "紧急" if task["urgent"] else "",
                 "长期" if task["long_term"] else "", "截止 " + task["deadline"] if task["deadline"] else ""]
        if any(flags):
            tags = TitleLabel("  ·  ".join(filter(None, flags)))
            setFont(tags, 12)
            tags.setTextColor("#8b36ba", "#d5a2f7")
            info.addWidget(tags)
        progress = QHBoxLayout()
        progress.addWidget(rail(task["progress"]), 1)
        steps = task["steps"]
        if steps:
            fraction = f'{sum(s["done"] for s in steps)}/{len(steps)}'
        else:
            fraction = "1/1" if task["progress"] == 100 else f'{task["progress"]}%'
        progress.addWidget(caption(fraction))
        info.addLayout(progress)
        scheduled = [s for s in steps if s["planned"]]
        if scheduled:
            finished = sum(s["done"] for s in scheduled)
            next_title = next((s["title"] for s in scheduled if not s["done"]), "已完成当天步骤")
            prefix = "今日" if task["day"] == planner.today() else "当日"
            focus = TitleLabel(f"{prefix} {finished}/{len(scheduled)} · {next_title}")
            setFont(focus, 12)
            focus.setTextColor("#8b36ba", "#d5a2f7")
            info.addWidget(focus)
        row.addLayout(info, 1)
        icon = Icon.UP if self.open else Icon.ACCEPT if task["progress"] == 100 else Icon.ADD
        self.disclose = tool(icon.colored(ACCENT, DARK_ACCENT), "收起步骤" if self.open else "展开步骤",
                             self.toggle)
        self.disclose.setStyleSheet("QToolButton {border-radius:15px;border:1px solid "
                                    + color("#dfcde9", "#705b7d") + "}")
        row.addWidget(self.disclose)
        body.addLayout(row)
        self.clicked.connect(self.toggle)
        if allocation:
            text = caption(allocation)
            text.setWordWrap(True)
            body.addWidget(text)
        if self.open:
            line = QFrame()
            line.setFixedHeight(1)
            line.setStyleSheet("background:" + color("#e6dced", "#51455b"))
            body.addWidget(line)
            for step in steps:
                body.addLayout(self.step_row(step))
            actions = QHBoxLayout()
            add = TransparentPushButton(Icon.ADD, "添加步骤")
            add.clicked.connect(lambda: step_editor(owner, surface, add, task))
            actions.addWidget(add)
            actions.addStretch()
            if task["state"] in ("待开始", "进行中", "已暂停"):
                active = task["state"] == "进行中"
                switch = tool(Icon.PAUSE if active else Icon.PLAY, "暂停任务" if active else "开始推进",
                              lambda: owner.submit(partial(planner.save_task, task["day"],
                                  {"state": "已暂停" if active else "进行中"}, task["id"], task["revision"]),
                                  owner.saved))
                actions.addWidget(switch)
            edit = TransparentPushButton(Icon.EDIT, "编辑任务")
            edit.clicked.connect(lambda: self.edit_task(edit))
            actions.addWidget(edit)
            body.addLayout(actions)
            if task["state"] == "受阻" and task["blocker"]:
                body.addWidget(caption("卡点 · " + task["blocker"]))
            if task["next_step"] and task["state"] != "已完成":
                body.addWidget(caption("下一步 · " + task["next_step"]))

    def toggle(self):
        key = self.task["id"]
        if self.open:
            self.owner.expanded.discard(key)
        else:
            self.owner.expanded.add(key)
        QTimer.singleShot(0, self.owner, self.owner.render)

    def edit_task(self, target):
        if self.surface is self.owner:
            self.owner.edit(self.task)
        else:
            task_editor(self.owner, self.surface, target, self.task["day"], self.task)

    def step_row(self, step):
        line = QHBoxLayout()
        line.setSpacing(7)
        check = StepCheck()
        check.setAccessibleName("完成步骤 · " + step["title"])
        check.setChecked(bool(step["done"]))
        check.setFixedWidth(23)
        def request_time():
            check.setChecked(bool(step["done"]))
            StepTime(self.owner, self.surface, check, self.task, step)
        check.clicked.connect(request_time)
        line.addWidget(check)
        name = StepName(step["title"])
        setFont(name, 13)
        if step["done"]:
            font = name.font()
            font.setStrikeOut(True)
            name.setFont(font)
            name.setTextColor(*MUTED)
        line.addWidget(name, 1)
        if step["done"]:
            line.addWidget(caption(minutes(step["minutes"]) if step["minutes"] else "未计时", True))
        elif step["planned"]:
            line.addWidget(caption("今日" if self.task["day"] == planner.today() else "当日", True))
        edit = tool(Icon.EDIT.colored(*MUTED), "编辑步骤 · " + step["title"],
                    lambda: step_editor(self.owner, self.surface, edit, self.task, step))
        edit.setFixedSize(24,24)
        edit.setIconSize(QSize(12,12))
        name.clicked.connect(edit.click)
        line.addWidget(edit)
        return line


