"""Pure, minute-resolution planning. No storage, model calls or system clock."""
from datetime import date
import re


def clock(n):
    return f"{n // 60:02}:{n % 60:02}"


def minute(text, *, end=False):
    if end and text == "24:00":
        return 1440
    if not re.fullmatch(r"(?:[01]?\d|2[0-3]):[0-5]\d", text):
        raise ValueError("钟点请填写 09:00 这样的 24 小时制时间")
    h, m = map(int, text.split(":"))
    return h * 60 + m


def windows(text):
    if not text.strip():
        return [(0, 1440)]
    spans = []
    for part in re.split("[,，、;；]", text.replace("：", ":")):
        pair = re.split(r"\s*[-–—~至]\s*", part.strip())
        if len(pair) != 2:
            raise ValueError("可用时段请填写 09:00-12:00,13:00-20:00")
        a, b = minute(pair[0]), minute(pair[1], end=True)
        if a >= b:
            raise ValueError("结束时间须晚于开始时间，请按天拆分跨夜时段")
        spans.append((a, b))
    spans.sort()
    if any(end > start for (_, end), (start, _) in zip(spans, spans[1:])):
        raise ValueError("可用时段有重叠，请更正")
    return spans


def format_spans(spans):
    return "、".join(f"{clock(a)}–{clock(b)}" for a, b in spans)


def deadline(day, value):
    if not value.strip():
        return ""
    parts = value.replace("T", " ").replace("：", ":").split()
    if len(parts) == 1:
        parts.insert(0, day)
    if len(parts) != 2:
        raise ValueError("截止请填写 18:00 或 2026-12-25 18:00")
    try:
        due = date.fromisoformat(parts[0]).isoformat()
    except ValueError as exc:
        raise ValueError("请检查截止日期") from exc
    return due + " " + clock(minute(parts[1], end=True))


def weighted(tasks):
    if not tasks:
        return 0
    if all(t["progress"] == 100 for t in tasks):
        return 100
    if any(not t["estimate"] for t in tasks):
        return min(99, round(sum(t["progress"] for t in tasks) / len(tasks)))
    return min(99, round(sum(t["estimate"] * t["progress"] for t in tasks) / sum(t["estimate"] for t in tasks)))


def projects(rows):
    groups = {}
    for task in rows:
        if task["project"]:
            groups.setdefault(task["project"], []).append(task)
    result = []
    for name, members in groups.items():
        phases = {}
        for t in members:
            phases.setdefault(t["stage"] or "未分阶段", []).append(t)
        stages = []
        for stage, tasks in phases.items():
            active = [t for t in tasks if t["progress"] < 100]
            stages.append(dict(name=stage, progress=weighted(tasks), count=len(tasks),
                               done=len(tasks)-len(active), blocked=sum(t["state"] == "受阻" for t in active),
                               spent=sum(t["spent"] for t in tasks),
                               open=[dict(id=t["id"], day=t["day"], title=t["title"]) for t in active]))
        ongoing = [name for name, group in phases.items() if any(t["state"]=="进行中" for t in group)]
        current = ongoing or [s["name"] for s in stages if s["progress"] < 100]
        deadlines = [t["deadline"] for t in members if t["deadline"] and t["progress"] < 100]
        result.append(dict(name=name, progress=weighted(members), stages=stages,
                           current=current, spent=sum(t["spent"] for t in members),
                           deadline=min(deadlines, default=""), count=len(members),
                           done=sum(t["progress"] == 100 for t in members)))
    return result


def topology(tasks):
    """A deterministic parent-first order, including multiple prerequisites."""
    pending = {k: 0 for k in tasks}
    children = {k: [] for k in tasks}
    for k, t in tasks.items():
        for p in t["depends"]:
            if p in tasks:
                children[p].append(k)
                pending[k] += 1
    order = [k for k, count in pending.items() if not count]
    for k in order:
        for child in children[k]:
            pending[child] -= 1
            if pending[child] == 0:
                order.append(child)
    if len(order) != len(tasks):
        raise ValueError("任务存在循环依赖，请检查前置任务")
    return order


def schedule(day, tasks, budget, spent, lost, window_text, now, past, priorities):
    spans = windows(window_text)
    remaining_spans = [(max(now, a), b) for a, b in spans if b > now]
    horizon = sum(b-a for a, b in remaining_spans)
    balance = None if budget is None else max(0, budget-spent-lost)
    capacity = horizon if balance is None else min(balance, horizon)
    warnings = []
    if budget is None and any(t["work"] for t in tasks):
        warnings.append("未设全天预算，以下仅按可用时段试排。")
    if budget is not None and spent+lost > budget:
        warnings.append(f"已用时间超过预算 {spent+lost-budget} 分钟。")
    if budget is not None and budget > sum(b-a for a,b in spans):
        warnings.append("全天预算大于可用时段总长，已按实际时段限制。")
    if balance is not None and balance > horizon and not past:
        warnings.append(f"账面剩 {balance} 分钟，时段内只剩 {horizon} 分钟。")
    share = sum(t["share"] for t in tasks)
    if share > 100:
        warnings.append(f"任务占比合计 {share}%，超过全天预算。")
    opened = {t["id"]: t for t in tasks if t["progress"] < 100}
    order = topology(opened)
    blocked, due, urgency, base, reserve, reason = {}, {}, {}, {}, {}, {}
    for k in order:
        t = opened[k]
        if t["state"] == "受阻":
            blocked[k] = "受阻 · " + t["blocker"]
        elif t["external_wait"]:
            blocked[k] = "等待其他日期的任务 · " + "、".join(t["external_wait"])
        for p in t["depends"]:
            if p in opened and (p in blocked or not opened[p]["work"] or opened[p]["work"] < opened[p]["left"]):
                blocked.setdefault(k, "前置尚不能完成 · " + opened[p]["title"])
        if t["deadline"] and t["deadline"][:10] <= day:
            due[k] = minute(t["deadline"][11:], end=True) if t["deadline"][:10] == day else 0
        else:
            due[k] = 1441
        urgency[k] = bool(t["rush"])
        base[k] = (1-int(t["urgent"]), priorities.index(t["priority"]), 1-int(t["long_term"]),
                   t["deadline"] or "9999", t["state"] != "进行中", k)
        reserve[k] = min(t["work"], max(0, t["protect"]-t["spent"]))
        why = []
        if t["rush"]:
            why.append("紧急插单")
        elif t["urgent"]:
            why.append("紧急")
        if t["deadline"]:
            why.append((t["deadline"][11:] if t["deadline"][:10] == day else t["deadline"]) + " 截止")
        if t["priority"] != "常规":
            why.append("重要性 " + t["priority"])
        if reserve[k]:
            why.append(f"保护 {reserve[k]} 分钟")
        elif t["long_term"]:
            why.append("长期目标")
        if t["state"] == "进行中":
            why.append("已在进行中")
        reason[k] = why
    # A prerequisite inherits the tightest constraint of reachable work.
    for k in reversed(order):
        if k in blocked or not opened[k]["work"]:
            continue
        for p in opened[k]["depends"]:
            if p not in opened:
                continue
            if due[k] < due[p] or urgency[k] > urgency[p] or base[k] < base[p] or reserve[k]:
                reason[p].append("先解锁「" + opened[k]["title"] + "」")
            due[p] = min(due[p], due[k])
            urgency[p] |= urgency[k]
            base[p] = min(base[p], base[k])
            if reserve[k]:
                reserve[p] = opened[p]["work"]

    def before(limit):
        return min(capacity, sum(max(0, min(limit, b)-a) for a,b in remaining_spans))

    rank = {k: i for i,k in enumerate(order)}
    ready = [k for k in order if k not in blocked and opened[k]["work"]]
    # Allocate hard deliveries first. A rush can run ahead only when the
    # deadline prefix can still fit (including gaps such as lunch).
    timed = sorted((k for k in ready if due[k] <= 1440), key=lambda k: (due[k], not urgency[k], base[k], rank[k]))
    rush = sorted((k for k in ready if urgency[k] and due[k] > 1440), key=lambda k: (base[k], rank[k]))
    # Move each rush left only across deliveries that will still meet their
    # deadline. Its prerequisites inherited urgency, so they cannot be crossed.
    fixed = []
    used = 0
    for k in timed + rush:
        pos = len(fixed)
        end = used + opened[k]["work"]
        if urgency[k]:
            while pos:
                previous = fixed[pos-1]
                if urgency[previous]:
                    break
                if end > before(due[previous]):
                    reason[previous].insert(0, "先保截止，插单提前会挤占交付时间")
                    break
                end -= opened[previous]["work"]
                pos -= 1
        fixed.insert(pos,k)
        used += opened[k]["work"]
    ordinary = sorted((k for k in ready if not urgency[k] and due[k] > 1440),
                      key=lambda k: (base[k], rank[k]))
    allocated = dict.fromkeys(order, 0)
    free = capacity

    def grant(k, request):
        nonlocal free
        if any(allocated[p] < opened[p]["left"] for p in opened[k]["depends"] if p in opened):
            return
        amount = min(free, request-allocated[k])
        allocated[k] += amount
        free -= amount

    for k in fixed:
        grant(k, opened[k]["work"])
    for k in ordinary:
        grant(k, reserve[k])
    for k in ordinary:
        grant(k, opened[k]["work"])

    cursor = now
    slots = []
    untimed = sorted((k for k in order if k not in blocked and not opened[k]["work"]),
                     key=lambda k: (not urgency[k], due[k], base[k], rank[k]))
    sequence = fixed + ordinary + untimed + [
        k for k in order if k in blocked]
    for k in sequence:
        t = opened[k]
        length = allocated[k]
        pieces = []
        left = length
        for a, b in remaining_spans:
            if left <= 0:
                break
            start = max(cursor, a)
            if b <= start:
                continue
            cursor = min(b, start+left)
            pieces.append((start, cursor))
            left -= cursor-start
        waiting = [opened[p]["title"] for p in t["depends"] if p in opened]
        if k in blocked:
            reason[k].insert(0, blocked[k])
        elif waiting:
            reason[k].append("须先完成 " + "、".join(waiting))
        if t["steps"] and not any(s["planned"] and not s["done"] for s in t["steps"]):
            reason[k].append("没有选入当天的未完成步骤")
        elif not t["left"]:
            reason[k].append("按实际用时记录")
        deferred = t["work"]-length
        if deferred and k not in blocked:
            reason[k].append("可用时间不足" if not waiting or length else "前置未排完")
        risk = ""
        if not past and t["deadline"] and t["deadline"][:10] <= day:
            limit = minute(t["deadline"][11:], end=True) if t["deadline"][:10] == day else 0
            gap = t["left"] - sum(max(0, min(b, limit)-a) for a,b in pieces)
            if gap > 0:
                risk = ("已过截止" if limit <= now else "截止前不足") + f"，差 {gap} 分钟"
                warnings.append(f'{t["title"]} · {risk}')
            elif not t["left"] and limit <= now:
                risk = "已过截止，任务未完成"
                warnings.append(f'{t["title"]} · {risk}')
        short = max(0, min(t["left"], t["protect"]-t["spent"])-length)
        if short and not past:
            warnings.append(f'{t["title"]} · 保护时间还差 {short} 分钟，请协调。')
        slots.append(dict(id=k, need=t["work"], assigned=length, deferred=deferred,
                          spans=pieces, time=format_spans(pieces), risk=risk, protected_gap=short,
                          waiting=waiting, blocked=blocked.get(k, ""),
                          reason=" · ".join(reason[k]) or "按重要性与清单顺序安排"))
    shortage = sum(s["deferred"] for s in slots if not s["blocked"])
    if shortage and not past:
        warnings.insert(0, f"待办超出 {shortage} 分钟，未排入的部分保留在原日。")
    if past:
        warnings = [w for w in warnings if "已用时间超过" in w]
    focus = next((s for s in slots if s["assigned"] and not s["waiting"]), None)
    action = None
    if focus:
        t = opened[focus["id"]]
        step = next((s["title"] for s in t["steps"] if s["planned"] and not s["done"]), "")
        start, end = focus["spans"][0]
        action = dict(id=t["id"], title=step or t["next_step"] or t["title"], task=t["title"],
                      reason=focus["reason"], start=clock(start), end=clock(end),
                      now=start == now, duration=end-start)
    return dict(plan=slots, action=action, warnings=warnings, capacity=capacity, free=free,
                available=None if budget is None else capacity, balance=balance, horizon=horizon,
                shortage=shortage, share=share, past=past, as_of=clock(now), windows=window_text)
