"""EveryTime's daily records and scheduling rules. Also usable from the chat via CLI."""
import argparse
import hashlib
import json
import math
import os
import sqlite3
import sys
from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import scheduling
import insights


def database_path():
    if os.environ.get("EVERYTIME_DB"):
        return Path(os.environ["EVERYTIME_DB"]).resolve()
    if getattr(sys, "frozen", False):
        # Distributions must not use the author's project DB or the extraction directory.
        root = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "EveryTime"
    else:
        root = Path(__file__).resolve().parent
    return root / "data" / "everytime.sqlite3"


DB = database_path()
LOCAL = timezone(timedelta(hours=8))
STATES = ("待开始", "进行中", "已暂停", "受阻", "已完成")
PRIORITIES = ("优先", "常规", "可延后")
EXTRA = dict(share=0, urgent=0, long_term=0, protect=0, deadline="", stage="", rush=0)
FIELDS = dict(title="", project="", estimate=0, priority="常规", state="待开始",
              progress=0, spent=0, remaining=None, blocker="", next_step="", **EXTRA)


def local_now():
    return datetime.now(LOCAL)


def today():
    return local_now().date().isoformat()


def db():
    con = sqlite3.connect(DB, timeout=3)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    return con


def initialize():
    DB.parent.mkdir(parents=True, exist_ok=True)
    with closing(db()) as con, con:
        con.execute("PRAGMA journal_mode=WAL")
        con.executescript("""
        CREATE TABLE IF NOT EXISTS days(day TEXT PRIMARY KEY, budget INTEGER);
        CREATE TABLE IF NOT EXISTS tasks(
            id INTEGER PRIMARY KEY, day TEXT NOT NULL, title TEXT NOT NULL, project TEXT NOT NULL,
            estimate INTEGER NOT NULL, priority TEXT NOT NULL, state TEXT NOT NULL,
            progress INTEGER NOT NULL, spent INTEGER NOT NULL, remaining INTEGER,
            blocker TEXT NOT NULL, next_step TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 1);
        CREATE INDEX IF NOT EXISTS tasks_day ON tasks(day);
        CREATE UNIQUE INDEX IF NOT EXISTS active_task ON tasks(day) WHERE state='进行中';
        CREATE TABLE IF NOT EXISTS steps(id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
            title TEXT NOT NULL, position INTEGER NOT NULL, done INTEGER NOT NULL DEFAULT 0,
            planned INTEGER NOT NULL DEFAULT 0);
        CREATE INDEX IF NOT EXISTS steps_task ON steps(task_id,position);
        CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, day TEXT NOT NULL,
            at TEXT NOT NULL, message TEXT NOT NULL, lost INTEGER NOT NULL DEFAULT 0);
        CREATE INDEX IF NOT EXISTS events_day ON events(day);
        CREATE TABLE IF NOT EXISTS day_windows(day TEXT PRIMARY KEY, spans TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS daily_reports(
            day TEXT PRIMARY KEY, version TEXT NOT NULL, body TEXT NOT NULL, generated_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS dependencies(
            task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
            parent_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE RESTRICT,
            PRIMARY KEY(task_id,parent_id), CHECK(task_id != parent_id));
        CREATE INDEX IF NOT EXISTS dependencies_parent ON dependencies(parent_id);
        CREATE INDEX IF NOT EXISTS tasks_project ON tasks(project,day);
        """)
        con.execute("BEGIN IMMEDIATE")
        if "minutes" not in {r["name"] for r in con.execute("PRAGMA table_info(steps)")}:
            con.execute("ALTER TABLE steps ADD COLUMN minutes INTEGER "
                        "CHECK(minutes IS NULL OR (done=1 AND minutes BETWEEN 1 AND 1440))")
        columns = {r["name"] for r in con.execute("PRAGMA table_info(tasks)")}
        for name, default in EXTRA.items():
            if name not in columns:
                spec = "TEXT NOT NULL DEFAULT ''" if default == "" else "INTEGER NOT NULL DEFAULT 0"
                con.execute(f"ALTER TABLE tasks ADD COLUMN {name} {spec}")


def event(con, day, message, lost=0):
    con.execute("INSERT INTO events(day,at,message,lost) VALUES(?,?,?,?)",
                (day, local_now().isoformat(timespec="seconds"), message, lost))


@contextmanager
def transaction(connection=None, *, write=True, preview=False):
    """Reuse a caller-owned transaction for multi-action plans and dry runs."""
    if connection is not None:
        yield connection
        return
    with closing(db()) as con, con:
        con.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield con
        if preview:
            con.rollback()


def save_task(day, changes, key=None, revision=None, *, connection=None):
    date.fromisoformat(day)
    if changes.keys() - FIELDS.keys() - {"depends"}:
        raise ValueError("存在未知字段")
    with transaction(connection) as con:
        old = None
        if key is not None:
            old = con.execute("SELECT * FROM tasks WHERE id=? AND day=?", (key, day)).fetchone()
            if not old or revision is not None and revision != old["revision"]:
                raise ValueError("任务已有更新，请重新打开后编辑。")
        values = {k: old[k] if old else v for k, v in FIELDS.items()}
        values.update({k:v for k,v in changes.items() if k in FIELDS})
        values["stage"] = values["stage"].strip()
        if values["stage"] and not values["project"].strip():
            raise ValueError("设置阶段时请填写所属项目")
        values["deadline"] = scheduling.deadline(day, values["deadline"])
        for name, high in (("share",100), ("protect",1440), ("urgent",1), ("long_term",1), ("rush",1)):
            n = values[name]
            if type(n) is not int or not 0 <= n <= high:
                raise ValueError(f"{name} 超出允许范围")
        if values["protect"]:
            values["long_term"] = 1
        if values["rush"]:
            values["urgent"] = 1
        if values["share"] and (not old or values["share"] != old["share"]):
            row = con.execute("SELECT budget FROM days WHERE day=?", (day,)).fetchone()
            if not row or not row["budget"]:
                raise ValueError("请先设置大于零的全天预算，再按百分比分配")
        parents = changes.get("depends")
        if isinstance(parents, str):
            try:
                parents = [int(i.strip()) for i in parents.replace("，", ",").split(",") if i.strip()]
            except ValueError as exc:
                raise ValueError("前置任务请填写数字编号，用逗号分隔") from exc
        if parents is None:
            parents = [r[0] for r in con.execute("SELECT parent_id FROM dependencies WHERE task_id=?", (key,))]
        if not isinstance(parents, (list,tuple)) or any(type(i) is not int for i in parents):
            raise ValueError("请检查前置任务编号")
        if len(set(parents)) != len(parents) or key in parents:
            raise ValueError("前置任务不能重复或引用自己")
        waiting = []
        for parent in parents:
            row = con.execute("SELECT day,progress,title FROM tasks WHERE id=?", (parent,)).fetchone()
            if not row or row["day"] > day:
                raise ValueError("前置任务不存在或在更晚日期")
            if row["progress"] < 100:
                waiting.append(row["title"])
            if key and con.execute("""
                WITH RECURSIVE ancestors(id) AS (
                    SELECT ? UNION SELECT parent_id FROM dependencies JOIN ancestors ON task_id=ancestors.id
                ) SELECT 1 FROM ancestors WHERE id=?""", (parent, key)).fetchone():
                raise ValueError("任务存在循环依赖")
        for name in ("title", "project", "next_step", "blocker"):
            values[name] = values[name].strip()
        if not values["title"]:
            raise ValueError("请输入任务名称")
        check_loss(con, day, values["title"], key, values["rush"])
        for name, low, high in (("estimate", 0, 99999), ("spent", 0, 99999),
                                ("progress", 0, 100), ("remaining", 0, 99999)):
            n = values[name]
            if name == "remaining" and n is None:
                continue
            if type(n) is not int or not low <= n <= high:
                raise ValueError(f"{name} 超出允许范围")
        if values["state"] not in STATES or values["priority"] not in PRIORITIES:
            raise ValueError("请检查状态和优先级")
        if old and con.execute("SELECT 1 FROM steps WHERE task_id=? LIMIT 1", (key,)).fetchone():
            timed = con.execute("SELECT COALESCE(SUM(minutes),0) FROM steps WHERE task_id=?", (key,)).fetchone()[0]
            if values["spent"] < timed:
                raise ValueError("累计用时不能少于已登记的步骤用时，请直接修改步骤。")
            if (values["progress"] != old["progress"] or
                    (values["state"] == "已完成") != (old["progress"] == 100)):
                raise ValueError("这项任务的进度由步骤计算，请在卡片中勾选或重新打开步骤。")
        if values["state"] == "已完成" and values["progress"] != 100:
            if "progress" in changes and old and old["state"] == "已完成":
                values["state"] = "已暂停"
            else:
                values["progress"] = 100
        if values["progress"] == 100:
            values["state"] = "已完成"
            values["remaining"] = None
        elif values["remaining"] == 0:
            raise ValueError("未完成任务的剩余时间至少为 1 分钟")
        if values["state"] == "待开始" and values["progress"]:
            values["state"] = "已暂停"
        if values["state"] == "受阻" and not values["blocker"]:
            raise ValueError("请写下卡在哪里，便于安排下一步")
        if waiting and values["state"] in ("进行中", "已完成"):
            raise ValueError("须先完成 " + "、".join(waiting))
        if values["state"] == "进行中":
            con.execute("UPDATE tasks SET state='已暂停',revision=revision+1 "
                        "WHERE day=? AND state='进行中' AND id!=?", (day, key or -1))
        if old:
            assignments = ",".join(f"{k}=?" for k in values)
            con.execute(f"UPDATE tasks SET {assignments},revision=revision+1 WHERE id=?",
                        (*values.values(), key))
        else:
            columns = ",".join(values)
            placeholders = ",".join("?" for _ in values)
            key = con.execute(f"INSERT INTO tasks(day,{columns}) VALUES(?,{placeholders})",
                              (day, *values.values())).lastrowid
        if "depends" in changes:
            con.execute("DELETE FROM dependencies WHERE task_id=?", (key,))
            con.executemany("INSERT INTO dependencies VALUES(?,?)", ((key,p) for p in parents))
        action = "更新" if old else "新增"
        event(con, day, f'{action} · {values["title"]}  /  {values["state"]} {values["progress"]}%')
        return key


def create_task(day, values, step_text="", *, connection=None):
    """Save the task and its initial checklist together or roll back both."""
    titles = [line.strip() for line in step_text.splitlines() if line.strip()]
    if titles and (values.get("progress") or values.get("state") == "已完成"):
        raise ValueError("有拆解步骤时，请先保存，再逐步勾选完成。")
    with transaction(connection) as con:
        key = save_task(day, values, connection=con)
        con.executemany("INSERT INTO steps(task_id,title,position,planned) VALUES(?,?,?,1)",
                        ((key, title, i) for i, title in enumerate(titles, 1)))
        return key


def save_step(day, task_id, *, step_id=None, title=None, done=None, planned=None, minutes=None,
              position=None, remove=False, expected=None, connection=None):
    """Mutate one ordered step and the parent aggregate in the same transaction."""
    if minutes is not None and (type(minutes) is not int or not 1 <= minutes <= 1440):
        raise ValueError("步骤用时应为 1 到 1440 分钟的整数")
    if title is not None:
        title = title.strip()
        if not title:
            raise ValueError("请输入步骤名称")
    with transaction(connection) as con:
        task = con.execute("SELECT * FROM tasks WHERE id=? AND day=?", (task_id, day)).fetchone()
        if not task:
            raise ValueError("找不到当天的任务")
        if done and con.execute("SELECT 1 FROM dependencies d JOIN tasks p ON d.parent_id=p.id "
                                "WHERE d.task_id=? AND p.progress<100", (task_id,)).fetchone():
            raise ValueError("请先完成前置任务")
        current = list(con.execute("SELECT * FROM steps WHERE task_id=? ORDER BY position,id", (task_id,)))
        order = [s["id"] for s in current]
        old = next((s for s in current if s["id"] == step_id), None)
        if step_id is not None and (not old or expected and any(old[k] != v for k,v in expected.items())):
            raise ValueError("这一步已有更新，请根据清单中的最新内容再编辑。")
        finished = not remove and (bool(done) if done is not None else bool(old and old["done"]))
        if minutes is not None and not finished:
            raise ValueError("请先勾选完成，再登记步骤用时。")
        previous = old["minutes"] if old else None
        duration = (minutes if minutes is not None else previous) if finished else None
        # Replace only this step's contribution. For an already completed legacy
        # step, allocate the existing unitemised total before adding new minutes.
        spent = task["spent"] - (previous or 0) + (duration or 0)
        if old and old["done"] and previous is None and duration:
            unitemised = task["spent"] - sum(s["minutes"] or 0 for s in current)
            spent -= min(duration, unitemised)
        if not 0 <= spent <= 99999:
            raise ValueError("请核对任务累计用时")
        if step_id is None:
            if not title or remove:
                raise ValueError("新增步骤需要名称")
            step_id = con.execute("INSERT INTO steps(task_id,title,position,done,planned,minutes) VALUES(?,?,?,?,?,?)",
                                  (task_id,title,len(order)+1,finished,True if planned is None else bool(planned),
                                   duration)).lastrowid
            order.append(step_id)
            message = "新增步骤"
        else:
            title = old["title"] if title is None else title
            if remove:
                con.execute("DELETE FROM steps WHERE id=?", (step_id,))
                order.remove(step_id)
                message = "移除步骤"
            else:
                con.execute("UPDATE steps SET title=?,done=?,planned=?,minutes=? WHERE id=?",
                            (title,finished,old["planned"] if planned is None else bool(planned),duration,step_id))
                message = ("完成步骤" if done else "重新打开步骤") if done is not None else "调整步骤"
        if position is not None and not remove:
            if not 1 <= position <= len(order):
                raise ValueError("步骤序号超出范围")
            order.remove(step_id)
            order.insert(position-1, step_id)
        if position is not None or remove:
            con.executemany("UPDATE steps SET position=? WHERE id=?", enumerate(order, 1))
        progress, state = task["progress"], task["state"]
        if order:
            completed = con.execute("SELECT COUNT(*) FROM steps WHERE task_id=? AND done=1", (task_id,)).fetchone()[0]
            progress = 100 if completed == len(order) else min(99, round(100*completed/len(order)))
            if progress == 100:
                state = "已完成"
            elif state == "已完成":
                state = "已暂停" if completed or spent else "待开始"
            elif completed and state == "待开始":
                active = con.execute("SELECT 1 FROM tasks WHERE day=? AND state='进行中'", (day,)).fetchone()
                state = "已暂停" if active else "进行中"
        elif remove:
            progress, state = 0, "待开始" if state == "已完成" else state
        if progress == 100 and task["progress"] < 100 and con.execute(
            "SELECT 1 FROM dependencies d JOIN tasks p ON d.parent_id=p.id WHERE d.task_id=? AND p.progress<100",
            (task_id,)).fetchone():
            raise ValueError("请先完成前置任务")
        con.execute("UPDATE tasks SET progress=?,state=?,spent=?,remaining=CASE WHEN ?=100 THEN NULL ELSE remaining END,"
                    "revision=revision+1 WHERE id=?", (progress,state,spent,progress,task_id))
        timing = f" · {duration} 分钟" if minutes is not None else ""
        event(con, day, f'{message} · {task["title"]} / {title}{timing}')
        return step_id


def normalized(text):
    return "".join(text.split()).casefold()


def check_loss(con, day, title, key=None, rush=False, *, recording=False):
    name = normalized(title)
    for r in con.execute("SELECT message FROM events WHERE day=? AND lost>0", (day,)):
        reason = r[0].removeprefix("突发 · ").rsplit("  /  占用 ",1)[0]
        if normalized(reason) == name:
            if recording:
                raise ValueError("已有相同突发记录，如有两次请区分名称。")
            if key is None or rush:
                raise ValueError("已登记为突发占时，请勿再次添加同一任务。")
    if recording or rush:
        for r in con.execute("SELECT id,title FROM tasks WHERE day=?", (day,)):
            if r["id"] != key and normalized(r["title"]) == name:
                raise ValueError("清单已有同名任务，请更新它的累计实际用时，避免重复扣时。")


def adjust(day, minutes, reason=None, *, windows=None, connection=None):
    date.fromisoformat(day)
    if type(minutes) is not int or not 0 <= minutes <= 1440:
        raise ValueError("一天的时间应在 0 到 1440 分钟之间")
    with transaction(connection) as con:
        if reason is None:
            con.execute("INSERT INTO days VALUES(?,?) ON CONFLICT(day) DO UPDATE SET budget=excluded.budget",
                        (day, minutes))
            detail = ""
            if windows is not None:
                spans = scheduling.windows(windows)
                text = scheduling.format_spans(spans) if windows.strip() else ""
                con.execute("INSERT INTO day_windows VALUES(?,?) ON CONFLICT(day) DO UPDATE SET spans=excluded.spans",
                            (day, text))
                detail = " · " + (text or "全天可排")
            event(con, day, f"全天预算调整为 {minutes} 分钟" + detail)
        else:
            if not reason.strip() or not minutes:
                raise ValueError("请填写突发事项及占用分钟数")
            check_loss(con, day, reason, recording=True)
            event(con, day, f"突发 · {reason.strip()}  /  占用 {minutes} 分钟", minutes)


def previous_routine(day, *, connection=None):
    """Offer optional templates only. Work, deadlines and dependencies never carry over."""
    with transaction(connection, write=False) as con:
        row = con.execute("""SELECT d.day, d.budget, COALESCE(w.spans,'') AS windows
                         FROM days d LEFT JOIN day_windows w ON d.day=w.day
                         WHERE d.day<? AND d.budget>0 ORDER BY d.day DESC LIMIT 1""", (day,)).fetchone()
        if not row:
            return None
        names = {normalized(r[0]) for r in con.execute("SELECT title FROM tasks WHERE day=?", (day,))}
        goals = []
        for t in con.execute("""SELECT id,revision,title,project,stage,priority,estimate,share,protect,long_term
                    FROM tasks WHERE day=? AND long_term=1 AND deadline='' AND rush=0
                    AND NOT EXISTS(SELECT 1 FROM steps WHERE task_id=tasks.id)
                    AND NOT EXISTS(SELECT 1 FROM dependencies WHERE task_id=tasks.id)
                    ORDER BY id""", (row["day"],)):
            name = normalized(t["title"])
            if name not in names:
                names.add(name)
                goals.append(dict(t))
    return dict(row, goals=goals)


def set_routine(before, minutes, windows, selected, *, preview=False):
    day = before["day"]
    with transaction(preview=preview) as con:
        current = snapshot(day,connection=con)
        if not same_records(current,before):
            raise ValueError("清单已变动，请重新打开预算。")
        if selected:
            routine = previous_routine(day,connection=con)
            if current["past"] or not routine or any(t not in routine["goals"] for t in selected):
                raise ValueError("请核对日期和上次的长期安排。")
            if len({t["id"] for t in selected}) != len(selected):
                raise ValueError("重复选择了长期目标")
        adjust(day,minutes,windows=windows,connection=con)
        for t in selected:
            save_task(day, {k:v for k,v in t.items() if k in FIELDS}, connection=con)


def need(task):
    if task["progress"] == 100:
        return 0
    if task["remaining"] is not None:
        return task["remaining"]
    if task.get("steps"):
        pending = sum(not s["done"] for s in task["steps"])
        return math.ceil(task["estimate"] * pending / len(task["steps"]))
    return math.ceil(task["estimate"] * (100 - task["progress"]) / 100)


def day_need(task):
    planned = [s for s in task["steps"] if s["planned"]]
    pending = sum(not s["done"] for s in task["steps"])
    if not task["steps"]:
        return need(task)
    if not pending:
        return 0
    return math.ceil(need(task) * sum(not s["done"] for s in planned) / pending)


def effective(task, budget):
    if task["share"] and budget:
        task["estimate"] = max(1, (budget * task["share"] + 50) // 100)
    return task


def project_summary(con, day, names=None):
    params = [day]
    query = """SELECT t.*, d.budget FROM tasks t LEFT JOIN days d ON t.day=d.day
               WHERE t.project!='' AND t.day<=?"""
    if names is not None:
        if not names:
            return []
        query += " AND t.project IN (" + ",".join("?" for _ in names) + ")"
        params.extend(names)
    rows = [effective(dict(r), r["budget"]) for r in con.execute(query+" ORDER BY t.day,t.id", params)]
    return scheduling.projects(rows)


def snapshot(day, *, connection=None, now=None):
    date.fromisoformat(day)
    now = now or local_now()
    if now.tzinfo:
        now = now.astimezone(LOCAL)
    today_key = now.date().isoformat()
    at = now.hour*60 + now.minute if day == today_key else 1440 if day < today_key else 0
    with transaction(connection, write=False) as con:
        row = con.execute("SELECT budget FROM days WHERE day=?", (day,)).fetchone()
        budget = row["budget"] if row else None
        row = con.execute("SELECT spans FROM day_windows WHERE day=?", (day,)).fetchone()
        window_text = row["spans"] if row else ""
        row = con.execute("SELECT generated_at FROM daily_reports WHERE day=?", (day,)).fetchone()
        report_at = row[0] if row else None
        tasks = [effective(dict(r), budget) for r in con.execute("SELECT * FROM tasks WHERE day=? ORDER BY id", (day,))]
        by_id = {t["id"]: t for t in tasks}
        for task in tasks:
            task.update(steps=[], depends=[], external_wait=[])
        for edge in con.execute("""SELECT d.*, p.title, p.day, p.progress FROM dependencies d
                      JOIN tasks p ON d.parent_id=p.id JOIN tasks t ON t.id=d.task_id
                      WHERE t.day=? ORDER BY d.parent_id""", (day,)):
            t = by_id[edge["task_id"]]
            t["depends"].append(edge["parent_id"])
            if edge["day"] != day and edge["progress"] < 100:
                t["external_wait"].append(edge["title"])
        for step in con.execute("SELECT s.* FROM steps s JOIN tasks t ON t.id=s.task_id "
                                "WHERE t.day=? ORDER BY s.task_id,s.position,s.id", (day,)):
            by_id[step["task_id"]]["steps"].append(dict(step))
        events = [dict(r) for r in con.execute("SELECT * FROM events WHERE day=? ORDER BY id DESC", (day,))]
        groups = project_summary(con, day, sorted({t["project"] for t in tasks if t["project"]}))
    lost = sum(e["lost"] for e in events)
    spent = sum(t["spent"] for t in tasks)
    for t in tasks:
        t.update(work=day_need(t), left=need(t))
    result = scheduling.schedule(day, tasks, budget, spent, lost, window_text, at, day < today_key, PRIORITIES)
    order = {slot["id"]:i for i,slot in enumerate(result["plan"])}
    tasks.sort(key=lambda t: order.get(t["id"], len(tasks)))
    if day > today_key and result["action"]:
        result["action"]["now"] = False
    return dict(day=day, tasks=tasks, events=events, budget=budget, lost=lost, spent=spent, report_at=report_at,
                estimate=sum(t["estimate"] for t in tasks), remaining=sum(map(need,tasks)),
                day_remaining=sum(map(day_need, tasks)), progress=scheduling.weighted(tasks),
                done=sum(t["progress"] == 100 for t in tasks), projects=groups, **result)


def review(day, period=28):
    if type(period) is not int or not 1 <= period <= 366:
        raise ValueError("请选择 1 至 366 天")
    end = min(today(), day)
    start = (date.fromisoformat(end)-timedelta(days=period-1)).isoformat()
    with transaction(write=False) as con:
        budgets = dict(con.execute("SELECT day,budget FROM days WHERE day BETWEEN ? AND ?", (start,end)))
        losses = dict(con.execute("SELECT day,SUM(lost) FROM events WHERE lost>0 AND day BETWEEN ? AND ? "
                                  "GROUP BY day", (start,end)))
        tasks = [effective(dict(r), budgets.get(r["day"])) for r in con.execute(
            "SELECT * FROM tasks WHERE day BETWEEN ? AND ? ORDER BY day,id", (start,end))]
        selected = snapshot(day,connection=con) if day == end else None
        saved = con.execute("SELECT * FROM daily_reports WHERE day=?", (day,)).fetchone()
    result = insights.summarize(start,end,tasks,losses,budgets,selected)
    result["report"] = (dict(saved, stale=saved["version"] != report_facts(selected)["记录版本"])
                        if saved and selected else None)
    return result


def same_records(a, b):
    # The clock can advance during inference without invalidating user data.
    def identity(d):
        return (d["day"], d["budget"], d["windows"], d["events"], d["projects"],
                sorted(d["tasks"], key=lambda t:t["id"]))
    return identity(a) == identity(b)


def difference(before, after):
    previous = {s["id"]:s for s in before["plan"]}
    names = {t["id"]:t["title"] for t in after["tasks"]}
    lines = []
    for s in after["plan"]:
        old = previous.get(s["id"])
        if old and (old["time"],old["deferred"],old["risk"]) == (s["time"],s["deferred"],s["risk"]):
            continue
        start = (old["time"] or "未排入") if old else "新增"
        end = s["time"] or "未排入"
        text = f'{names[s["id"]]}  ·  {start} → {end}'
        if s["deferred"]:
            text += f'，待协调 {s["deferred"]} 分钟'
        if s["reason"] and (s["deferred"] or not old or s["risk"]):
            text += "  ·  " + s["reason"]
        lines.append(text)
    return lines


def advice(data):
    if data.get("past"):
        return "历史记录 · 查看当日复盘"
    if not data["tasks"]:
        return "和助手聊聊今天的安排"
    if not data["plan"]:
        return "当天任务已完成，可以收工复盘"
    action = data["action"]
    if action:
        prefix = "建议先做" if action["now"] else action["start"] + " 开始"
        suffix = f' · 超出 {data["shortage"]} 分钟' if data["shortage"] else ""
        return prefix + " · " + action["title"] + suffix
    by_id = {t["id"]:t for t in data["tasks"]}
    for slot in data["plan"]:
        t = by_id[slot["id"]]
        if not slot["blocked"] and not slot["waiting"] and not t["left"]:
            step = next((s["title"] for s in t["steps"] if not s["done"] and s["planned"]), "")
            if step or not t["steps"]:
                return "下一步 · " + (step or t["next_step"] or t["title"])
    if not data["capacity"]:
        return "预算已用完或已到收工时间，请重新取舍"
    blocked = next((s["blocked"] for s in data["plan"] if s["blocked"]), "")
    return blocked or "当前没有排入当天的待办步骤"


def report(day=None):
    """Facts for Codex, including unfinished work and all steps, independent of scheduling."""
    day = day or (local_now().date() - timedelta(days=1)).isoformat()
    return report_facts(snapshot(day))


def report_facts(data):
    day = data["day"]
    tasks = []
    for t in sorted(data["tasks"], key=lambda item: item["id"]):
        steps = [dict(步骤=s["title"], 完成=bool(s["done"]), 用时分钟=s["minutes"],
                      列入当天=bool(s["planned"])) for s in t["steps"]]
        tasks.append(dict(编号=t["id"], 任务=t["title"], 项目=t["project"], 阶段=t["stage"],
                          状态=t["state"], 进度百分比=t["progress"], 已登记分钟=t["spent"],
                          其中未分配到步骤的分钟=t["spent"]-sum(s["minutes"] or 0 for s in t["steps"]),
                          卡点=t["blocker"], 下一步=t["next_step"], 截止=t["deadline"],
                          优先级=t["priority"], 紧急=bool(t["urgent"]), 前置编号=t["depends"],
                          等待跨日任务=t["external_wait"], 步骤=steps))
    steps = [s for t in data["tasks"] for s in t["steps"]]
    facts = dict(日期=day, 时区="北京时间", 任务数=len(tasks), 完成任务=data["done"],
                未完成任务=len(tasks)-data["done"], 步骤数=len(steps),
                完成步骤=sum(s["done"] for s in steps),
                已完成但未分步计时=sum(s["done"] and s["minutes"] is None for s in steps),
                工作已登记分钟=data["spent"], 另计突发分钟=data["lost"],
                突发=[dict(记录=e["message"], 分钟=e["lost"]) for e in reversed(data["events"]) if e["lost"]],
                任务清单=tasks)
    # Scheduling, current clock and past reports are intentionally excluded.
    facts["记录版本"] = hashlib.sha256(json.dumps(facts, sort_keys=True).encode()).hexdigest()[:16]
    return facts


def save_report(day, version, body):
    body = body.strip()
    if not body or len(body) > 50000 or day > today():
        raise ValueError("请检查日报日期和正文。")
    with transaction() as con:
        if report_facts(snapshot(day, connection=con))["记录版本"] != version:
            raise ValueError("生成期间清单已更新，请根据最新记录重新生成日报。")
        con.execute("""INSERT INTO daily_reports(day,version,body,generated_at) VALUES(?,?,?,?)
                       ON CONFLICT(day) DO UPDATE SET version=excluded.version,body=excluded.body,
                       generated_at=excluded.generated_at""", (day, version, body, local_now().isoformat()))


def cli():
    p = argparse.ArgumentParser(description="EveryTime 每日工作清单")
    p.add_argument("--day", help="YYYY-MM-DD，report 默认北京昨天，其余默认今天")
    sub = p.add_subparsers(required=True, dest="command")
    sub.add_parser("show")
    sub.add_parser("report", help="汇总日报所需的实际记录")
    archive = sub.add_parser("save-report", help="从 UTF-8 标准输入保存指定日期的日报正文")
    archive.add_argument("--version", required=True, help="report 输出的记录版本")
    for command in ("add", "edit"):
        form = sub.add_parser(command)
        if command == "edit":
            form.add_argument("id", type=int)
        for name, default in FIELDS.items():
            form.add_argument("--" + name.replace("_", "-"), dest=name,
                              type=int if type(default) is int or name == "remaining" else str,
                              required=command == "add" and name == "title",
                              default=argparse.SUPPRESS)
        form.add_argument("--depends", default=argparse.SUPPRESS, help="前置任务编号，以逗号分隔")
        form.add_argument("--auto-remaining", action="store_true")
    for command in ("step-add", "step-edit", "step-remove"):
        form = sub.add_parser(command)
        form.add_argument("task_id", type=int)
        if command != "step-add":
            form.add_argument("step_id", type=int)
        if command != "step-remove":
            form.add_argument("--title", required=command == "step-add")
            form.add_argument("--done", action=argparse.BooleanOptionalAction)
            form.add_argument("--minutes", type=int, help="该步骤实际用时，修改时覆盖原值")
            form.add_argument("--today", dest="planned", action=argparse.BooleanOptionalAction)
            form.add_argument("--position", type=int)
    budget = sub.add_parser("budget")
    budget.add_argument("minutes", type=int)
    budget.add_argument("--windows", help="09:00-12:00,13:00-20:00")
    sub.add_parser("projects")
    sub.add_parser("review").add_argument("--period", type=int, default=28)
    rush = sub.add_parser("rush")
    rush.add_argument("minutes", type=int)
    rush.add_argument("title")
    rush.add_argument("--deadline", default="")
    rush.add_argument("--commit", action="store_true", help="确认后才保存，默认只预览")
    interruption = sub.add_parser("interrupt")
    interruption.add_argument("minutes", type=int)
    interruption.add_argument("reason")
    args = vars(p.parse_args())
    command, day = args.pop("command"), args.pop("day")
    if command in ("report", "save-report") and not DB.is_file():
        p.error("没有找到 EveryTime 数据库，请检查项目目录。")
    initialize()
    if command == "report":
        print(json.dumps(report(day), ensure_ascii=False, indent=2))
        return
    if command == "save-report":
        if not day:
            p.error("请在 save-report 前用 --day 指定工作日期")
        save_report(day, args["version"], sys.stdin.read())
        print(f"已保存 {day} 工作日报")
        return
    day = day or today()
    if command in ("add", "edit"):
        if args.pop("auto_remaining"):
            args["remaining"] = None
        key = args.pop("id", None)
        save_task(day, args, key)
    elif command in ("budget", "interrupt"):
        adjust(day, args["minutes"], args.get("reason"), windows=args.get("windows"))
    elif command == "review":
        print(json.dumps(review(day, args["period"]), ensure_ascii=False, indent=2))
        return
    elif command == "rush":
        import assistant_plan
        before = snapshot(day)
        actions = [dict(op="rush", title=args["title"], estimate=args["minutes"], deadline=args["deadline"])]
        after = assistant_plan.process(before, actions, commit=args["commit"])
        print("已确认" if args["commit"] else "预览，未保存")
        print(assistant_plan.preview_text(before, after))
        return
    elif command == "projects":
        with transaction(write=False) as con:
            print(json.dumps(project_summary(con, day), ensure_ascii=False, indent=2))
        return
    elif command.startswith("step-"):
        save_step(day, **args, remove=command == "step-remove")
    print(json.dumps(snapshot(day), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    cli()
