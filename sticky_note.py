"""The default, compact desktop surface for EveryTime."""
import sys
from functools import partial

if sys.platform == "win32":
    from ctypes import c_short
    from ctypes.wintypes import MSG
    import win32api
    import win32con
    import win32gui

from PySide6.QtCore import Qt, QDate, QPoint, QRectF, QTimer
from PySide6.QtGui import QFont, QGuiApplication, QPainterPath, QRegion
from PySide6.QtWidgets import QApplication, QWidget, QFrame, QHBoxLayout, QVBoxLayout
from qfluentwidgets import (Action, CaptionLabel, FluentIcon as Icon, RoundMenu, ScrollArea, TransparentPushButton,
                            StrongBodyLabel, InfoBar, setFont)

from timeline import NoteCard, TaskCard, badge, color, task_editor, tool, minutes
import planner


class DeskList(QWidget):
    def __init__(self, owner):
        self.settings = owner.settings
        self.pinned = self.settings.value("note/pinned", True, type=bool)
        flags = Qt.Window | Qt.FramelessWindowHint
        if self.pinned:
            flags |= Qt.WindowStaysOnTopHint
        super().__init__(None, flags)
        self.owner = owner
        self.setWindowTitle("EveryTime · 今日便签")
        self.setWindowIcon(owner.windowIcon())
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.positioned = False
        self.anchor = None
        self.drag_offset = None
        self.pending_display = None
        self.day = planner.today()
        self.effect = None
        if sys.platform == "win32":
            from qframelesswindow.windows.window_effect import WindowsWindowEffect
            self.effect = WindowsWindowEffect(self)

        self.surface = QFrame(self, objectName="noteSurface")
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.addWidget(self.surface)
        box = QVBoxLayout(self.surface)
        box.setContentsMargins(12, 12, 12, 12)
        box.setSpacing(9)
        self.heading = QWidget()
        self.heading.setCursor(Qt.SizeAllCursor)
        head = QHBoxLayout(self.heading)
        head.setContentsMargins(6, 2, 2, 2)
        head.setSpacing(5)
        title_block = QVBoxLayout()
        title_block.setSpacing(1)
        self.title = StrongBodyLabel("今日清单")
        setFont(self.title, 19, QFont.DemiBold)
        self.caption = CaptionLabel()
        for item in (self.title, self.caption):
            item.setAttribute(Qt.WA_TransparentForMouseEvents)
            title_block.addWidget(item)
        head.addLayout(title_block, 1)
        self.assistant = tool(Icon.CHAT, "计划助手", lambda: self.restore(self.owner.assistant))
        head.addWidget(self.assistant)
        self.add = tool(Icon.ADD, "添加任务", self.new_task)
        self.more = tool(Icon.MORE, "更多选项", self.menu)
        head.addWidget(self.add)
        head.addWidget(self.more)
        box.addWidget(self.heading)
        self.hint = TransparentPushButton(Icon.DATE_TIME, "和助手聊聊今天的安排")
        self.hint.setFixedWidth(352)
        self.hint.clicked.connect(lambda: self.restore(self.owner.assistant))
        focus_row = QHBoxLayout()
        focus_row.setSpacing(0)
        focus_row.addWidget(self.hint)
        self.start_now = tool(Icon.PLAY, "开始推荐的任务", self.begin)
        self.start_now.hide()
        focus_row.addWidget(self.start_now)
        box.addLayout(focus_row)
        self.context = CaptionLabel()
        self.context.setTextFormat(Qt.PlainText)
        self.context.setWordWrap(True)
        self.context.setFixedWidth(344)
        self.context.setContentsMargins(10,0,4,4)
        box.addWidget(self.context)
        self.scroll = ScrollArea()
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.enableTransparentBackground()
        self.scroll.viewport().setAutoFillBackground(False)
        box.addWidget(self.scroll)
        self.save_position = QTimer(self)
        self.save_position.setSingleShot(True)
        self.save_position.timeout.connect(self.remember_position)
        self.setFixedWidth(378)
        self.apply_theme()
        self.display({"day": self.day, "tasks": [], "done": 0})

    def apply_theme(self):
        self.surface.setStyleSheet("QFrame#noteSurface {border-radius:22px; border:1px solid "
            + color("rgba(255,255,255,175)", "rgba(233,222,255,65)") + ";background:"
            + color("rgba(236,230,244,183)", "rgba(35,31,43,213)") + "}")
        self.context.setTextColor("#675d72", "#d6c3e6")
        self.caption.setTextColor("#675d72", "#c6bccc")
        if self.effect and self.drag_offset is None:
            self.effect.setAcrylicEffect(self.winId(), color("E8DCF330", "30263940"), False)

    def display(self, data):
        if self.drag_offset is not None:
            self.pending_display = data
            return
        self.day = data["day"]
        d = QDate.fromString(self.day, "yyyy-MM-dd")
        weekday = "一二三四五六日"[d.dayOfWeek()-1]
        day_text = f"{d.month()}月{d.day()}日  周{weekday}"
        tasks = data["tasks"]
        advice = planner.advice(data)
        action = data.get("action")
        self.focus_task = next((t for t in tasks if action and action["now"] and action["id"] == t["id"]
                                and t["state"] != "进行中"), None)
        self.start_now.setVisible(bool(self.focus_task))
        self.hint.setFixedWidth(322 if self.focus_task else 352)
        if action:
            advice = ("现在先做  ·  " if action["now"] else action["start"] + "  ·  ") + action["title"]
            detail = f'{action["start"]}–{action["end"]}  ·  {action["reason"]}'
            if data["warnings"]:
                detail += "\n" + data["warnings"][0]
            self.context.setText(detail)
        else:
            self.context.setText(data["warnings"][0] if data.get("warnings") else "")
        self.context.setVisible(bool(self.context.text()))
        self.hint.setToolTip(advice)
        self.hint.setText(self.hint.fontMetrics().elidedText(advice, Qt.ElideRight, self.hint.width()-60))
        self.hint.setAccessibleName(advice)
        self.caption.setText(day_text + (f'  ·  完成 {data["done"]}/{len(tasks)}  ·  {minutes(data["spent"])}' if tasks else ""))
        position = self.scroll.verticalScrollBar().value()
        content = QWidget()
        content.setObjectName("noteRows")
        content.setStyleSheet("QWidget#noteRows {background:transparent}")
        rows = QVBoxLayout(content)
        rows.setContentsMargins(0, 0, 0, 0)
        rows.setSpacing(7)
        for task in tasks:
            rows.addWidget(TaskCard(self.owner, self, task))
        if not tasks:
            empty = NoteCard()
            line = QHBoxLayout(empty)
            line.setContentsMargins(15, 14, 15, 14)
            line.setSpacing(12)
            line.addWidget(badge(Icon.QUICK_NOTE))
            words = QVBoxLayout()
            words.addWidget(StrongBodyLabel("今天还没有任务"))
            hint = CaptionLabel("点这里添加第一项任务")
            hint.setTextColor("#71657e", "#cbbad5")
            words.addWidget(hint)
            line.addLayout(words, 1)
            empty.clicked.connect(self.new_task)
            rows.addWidget(empty)
        content.ensurePolished()
        height = rows.sizeHint().height()
        content.setMinimumHeight(height)
        self.scroll.setWidget(content)
        content.setAutoFillBackground(False)
        area = self.screen().availableGeometry()
        self.scroll.setFixedHeight(min(height, max(80, min(500, area.height()-190-self.context.sizeHint().height()))))
        self.surface.layout().invalidate()
        self.setFixedHeight(self.surface.sizeHint().height())
        self.scroll.verticalScrollBar().setValue(position)
        if self.isVisible() and self.screen().availableGeometry().intersected(self.frameGeometry()).isEmpty():
            self.place(self.pos())

    def begin(self):
        t = self.focus_task
        if t and t["day"] == planner.today():
            self.owner.submit(partial(planner.save_task, self.day, {"state":"进行中"}, t["id"], t["revision"]),
                              self.owner.saved)

    def place(self, pos):
        screen = QGuiApplication.screenAt(pos) if isinstance(pos, QPoint) else None
        area = (screen or QGuiApplication.primaryScreen()).availableGeometry()
        if not screen:
            pos = QPoint(area.right()-self.width()-23, area.top()+48)
        self.move(max(area.left(), min(pos.x(), area.right()-self.width()+1)),
                  max(area.top(), min(pos.y(), area.bottom()-self.height()+1)))

    def showEvent(self, event):
        super().showEvent(event)
        self.apply_theme()
        if not self.positioned:
            self.place(self.settings.value("note/position"))
            self.positioned = True

    def resizeEvent(self, event):
        super().resizeEvent(event)
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(self.rect()), 22, 22)
        self.setMask(QRegion(clip.toFillPolygon().toPolygon()))

    def nativeEvent(self, event_type, message):
        if sys.platform == "win32" and event_type == b"windows_generic_MSG" and self.positioned:
            msg = MSG.from_address(int(message))
            if msg.message == win32con.WM_LBUTTONDOWN:
                # The press is in physical client pixels. Use Qt coordinates only
                # for hit testing; keep the grab point in physical pixels.
                x = c_short(msg.lParam & 0xffff).value
                y = c_short((msg.lParam >> 16) & 0xffff).value
                scale = self.devicePixelRatioF()
                point = QPoint(int(x / scale), int(y / scale))
                hit = self.childAt(point)
                if self.heading.geometry().contains(point) and hit not in (self.add, self.more, self.assistant):
                    px, py = win32gui.ClientToScreen(msg.hWnd, (x, y))
                    left, top, _, _ = win32gui.GetWindowRect(msg.hWnd)
                    self.drag_offset = px - left, py - top
                    self.save_position.stop()
                    win32gui.SetCapture(msg.hWnd)
                    if self.effect:
                        self.effect.removeBackgroundEffect(msg.hWnd)
                    return True, 0
            elif self.drag_offset is not None:
                if msg.message in (win32con.WM_MOUSEMOVE, win32con.WM_LBUTTONUP):
                    px, py = win32api.GetCursorPos()
                    dx, dy = self.drag_offset
                    dest = (px - dx, py - dy)
                    if win32gui.GetWindowRect(msg.hWnd)[:2] != dest:
                        win32gui.SetWindowPos(msg.hWnd, 0, *dest, 0, 0,
                                              win32con.SWP_NOSIZE | win32con.SWP_NOZORDER |
                                              win32con.SWP_NOACTIVATE | win32con.SWP_NOOWNERZORDER)
                    if msg.message == win32con.WM_LBUTTONUP:
                        self.end_drag(msg.hWnd)
                    return True, 0
                if msg.message in (win32con.WM_CAPTURECHANGED, win32con.WM_CANCELMODE):
                    self.end_drag(msg.hWnd, release=msg.message == win32con.WM_CANCELMODE)
        return super().nativeEvent(event_type, message)

    def end_drag(self, hwnd, release=True):
        self.drag_offset = None
        if release and win32gui.GetCapture() == hwnd:
            win32gui.ReleaseCapture()
        if self.effect:
            self.effect.setAcrylicEffect(hwnd, color("E8DCF330", "30263940"), False)
        if self.pending_display is not None:
            data, self.pending_display = self.pending_display, None
            self.display(data)
        self.save_position.start(100)

    def mousePressEvent(self, event):
        if (sys.platform != "win32" and event.button() == Qt.LeftButton
                and self.heading.geometry().contains(event.position().toPoint())):
            self.anchor = None
            if not self.windowHandle().startSystemMove():
                self.anchor = event.position().toPoint()
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.anchor is not None and event.buttons() & Qt.LeftButton:
            self.place(event.globalPosition().toPoint() - self.anchor)
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self.anchor = None
        super().mouseReleaseEvent(event)

    def moveEvent(self, event):
        super().moveEvent(event)
        if self.positioned and self.drag_offset is None:
            self.save_position.start(350)

    def remember_position(self):
        self.settings.setValue("note/position", self.pos())

    def pin(self):
        self.pinned = not self.pinned
        self.settings.setValue("note/pinned", self.pinned)
        pos = self.pos()
        self.setWindowFlag(Qt.WindowStaysOnTopHint, self.pinned)
        self.show()
        self.place(pos)

    def menu(self):
        menu = RoundMenu(parent=self)
        menu.setAttribute(Qt.WA_DeleteOnClose)
        for icon, name, action in (
                (Icon.ADD, "紧急插单", self.rush),
                (Icon.DATE_TIME, "时间安排", lambda: self.restore(self.owner.agenda)),
                (Icon.HISTORY, "工作日报", lambda: self.restore(self.owner.review)),
                (Icon.CHAT, "复制今日情况给 AI", self.copy_report),
                (Icon.EDIT, "详细工作台", lambda: self.restore(self.owner.board)),
                (Icon.PIN, "取消置顶" if self.pinned else "保持置顶", self.pin),
                (Icon.CONSTRACT, "切换明暗", self.owner.change_theme),
                (Icon.UPDATE, "检查更新", self.owner.updates.open),
                (Icon.CLOSE, "退出便签", self.close)):
            menu.addAction(Action(icon, name, menu, triggered=action))
        menu.exec(self.more.mapToGlobal(QPoint(0, self.more.height())))

    def copy_report(self):
        self.owner.submit(lambda: planner.snapshot(planner.today()), self.report_ready)

    def report_ready(self, data, error):
        if error:
            return
        lines = [f'这是我 {data["day"]} 的工作清单，请结合我的补充帮我分析和安排。']
        if data["action"]:
            a = data["action"]
            lines.append(f'建议先做 {a["title"]}，{a["start"]}–{a["end"]}，依据为{a["reason"]}。')
        lines.extend(data["warnings"])
        lines.append(f'工作已登记 {data["spent"]} 分钟（已含步骤），另计突发 {data["lost"]} 分钟。')
        lines.extend(e["message"] for e in data["events"] if e["lost"])
        for task in data["tasks"]:
            lines.append(f'\n• {task["title"]}｜{task["state"]}｜{task["progress"]}%｜已登记 {task["spent"]} 分钟')
            if task["project"] or task["stage"]:
                lines.append(f'  项目 {task["project"]} / {task["stage"]}')
            if task["deadline"]:
                lines.append("  截止 " + task["deadline"])
            if task["protect"]:
                lines.append(f'  保底 {task["protect"]} 分钟')
            for step in task["steps"]:
                mark = "✓" if step["done"] else "○"
                planned = "（今日）" if step["planned"] else ""
                duration = " · " + (minutes(step["minutes"]) if step["minutes"] else "未计时") if step["done"] else ""
                lines.append(f'  {mark} {step["title"]}{planned}{duration}')
            if task["blocker"]:
                lines.append("  卡点：" + task["blocker"])
            if task["next_step"]:
                lines.append("  下一步：" + task["next_step"])
        lines.append("\n我的补充：")
        QApplication.clipboard().setText("\n".join(lines))
        InfoBar.success("已复制今日情况", "粘贴到当前对话，再补充你的问题。", parent=self, duration=4000)

    def restore(self, page=None):
        self.owner.showNormal()
        self.owner.switchTo(page or self.owner.board)
        self.owner.render()
        self.hide()
        self.owner.raise_()
        self.owner.activateWindow()

    def rush(self):
        self.restore(self.owner.agenda)
        if self.owner.data and self.owner.data["day"] == self.day:
            self.owner.rush()

    def new_task(self):
        task_editor(self.owner, self, self.add, self.day)

    def closeEvent(self, event):
        self.remember_position()
        super().closeEvent(event)
        self.owner.close()
