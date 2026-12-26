"""Descriptive summaries for recorded days. Never writes plans or preferences."""
from collections import defaultdict
from statistics import median

MIN_SAMPLES = 5


def forecasts(tasks):
    groups = defaultdict(list)
    for t in tasks:
        if t["progress"] == 100 and t["spent"] > 0:
            groups[t["project"], t["title"]].append(t["spent"])
    return [dict(project=p, title=name, count=len(times), minutes=int(median(times)+.5),
                 low=min(times), high=max(times))
            for (p,name),times in groups.items() if len(times) >= MIN_SAMPLES]


def summarize(start, end, tasks, losses, budgets, selected):
    by_day = defaultdict(list)
    by_project = defaultdict(int)
    completed, goals, measured = [], [], []
    for t in tasks:
        by_day[t["day"]].append(t)
        by_project[t["project"] or "未归项目"] += t["spent"]
        if t["progress"] == 100:
            completed.append(t)
            if t["spent"] > 0:
                measured.append(t)
        if t["protect"]:
            goals.append(t)
    days = []
    for day in sorted(set(budgets) | set(by_day) | set(losses), reverse=True):
        items = by_day[day]
        days.append(dict(day=day, spent=sum(t["spent"] for t in items), lost=losses.get(day,0),
                         budget=budgets.get(day), done=sum(t["progress"] == 100 for t in items),
                         count=len(items), growth=sum(t["spent"] for t in items if t["long_term"])))
    recorded = [d for d in days if d["count"] or d["lost"]]
    growth = [d for d in recorded if d["growth"]]
    hit = [t for t in goals if t["spent"] >= t["protect"]]
    compared = [t for t in measured if t["estimate"]]
    overruns = [t for t in compared if t["spent"] > t["estimate"]]
    loss_days = [d for d in recorded if d["lost"]]
    trends, advice = [], []
    if recorded:
        trends.append(f'{len(recorded)} 个有任务或占时记录的日子中，{len(growth)} 天实际投入长期目标，'
                      f'{len(loss_days)} 天有额外占时。')
    if goals:
        trends.append(f'{len(goals)} 次保底计划中，{len(hit)} 次已记满目标分钟。')
        missing = defaultdict(int)
        for t in goals:
            missing[t["title"]] += max(0,t["protect"]-t["spent"])
        target = max(missing, key=missing.get)
        if missing[target]:
            advice.append(f'「{target}」累计少记 {missing[target]} 分钟。先核对漏记，下周把它排到第一个交付后的空档。')
        else:
            advice.append("已记录的保底投入都达标，下周可按原节奏继续。")
    if measured:
        trends.append(f'{len(measured)} 项已完成任务登记了用时。'
                      f'另有 {len(completed)-len(measured)} 项完成后未登记用时。')
    elif completed:
        trends.append(f'{len(completed)} 项已完成任务没有用时记录，未用于预测。')
    if compared:
        trends.append(f'{len(compared)} 项同时有估时和用时，其中 {len(overruns)} 项超过估时。')
    if len(compared) >= MIN_SAMPLES:
        typical = int(100*median(t["spent"]/t["estimate"] for t in compared)+.5)
        trends.append(f"实际与预估用时之比的中位数为 {typical}%。")
        if typical > 110:
            advice.append(f"近期时长常被低估，下一轮初排可先为每小时工作多留 {round((typical-100)*.6)} 分钟，再按具体任务核对。")
    if len(loss_days) >= 3:
        buffer = round(median(d["lost"] for d in loss_days))
        advice.append(f"有额外占时的日子里，占时中位数为 {buffer} 分钟。下周容易被打断的日子可先留这么多缓冲。")
    if not goals and recorded:
        advice.append("还没有保底记录。下周选一件想坚持的事，在任务的「更多安排」里设置可持续的每日投入。")
    daily = []
    if selected:
        remaining = [t for t in selected["tasks"] if t["progress"] < 100]
        steps = [s for t in selected["tasks"] for s in t["steps"]]
        daily.append(f'完成 {selected["done"]}/{len(selected["tasks"])} 项，整体进度 {selected["progress"]}%。'
                     f'共完成 {sum(s["done"] for s in steps)}/{len(steps)} 步，还有 {len(remaining)} 项未完成。')
        top = max(selected["tasks"], key=lambda t:t["spent"], default=None)
        if top and top["spent"]:
            daily.append(f'投入最多的是「{top["title"]}」，累计 {top["spent"]} 分钟，完成 {top["progress"]}%。')
        for t in remaining:
            if t["state"] == "受阻":
                daily.append(f'「{t["title"]}」受阻 · {t["blocker"]}' + ("，下一步 " + t["next_step"] if t["next_step"] else ""))
        if remaining:
            first = next((t for t in remaining if t["state"] != "受阻" and t["work"] and not
                          t["external_wait"] and not any(r["id"] in t["depends"] for r in remaining)),None)
            if first:
                daily.append(f'下次排期先核对「{first["title"]}」的剩余 {first["left"]} 分钟。未自动顺延。')
        checked = [t for t in selected["tasks"] if t["protect"]]
        if checked:
            daily.append("保底投入（已用 / 目标）  " + "、".join(
                f'{t["title"]} {t["spent"]}/{t["protect"]} 分' for t in checked))
    return dict(start=start,end=end,days=days,daily=daily,trends=trends,advice=advice,
                spent=sum(d["spent"] for d in days), lost=sum(losses.values()),
                growth=sum(d["growth"] for d in days),count=len(tasks),done=len(completed),
                projects=sorted(by_project.items(),key=lambda row:-row[1]),
                forecasts=forecasts(tasks), recorded=len(recorded), measured=len(measured))
