import bisect
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta

from . import db, timeutil
from .config import BACKFILL_DAYS, DEFAULT_CHALLENGE_NAME, DEFAULT_GOAL

ONE = timedelta(days=1)
# pastel member colors
COLORS = ["#f6c6b0", "#bcd8f1", "#c9c1f0", "#f3dc9c", "#f2c2d1", "#b7e2d8", "#e7cfb4", "#c6d0f5", "#dfe5ae", "#d9c4e9"]


@dataclass
class Ctx:
    today: date
    start: date
    goal: int  # today's goal
    name: str
    goals: list[tuple[str, int]] = field(default_factory=list)  # (from-day ISO, goal), sorted

    def goal_on(self, d: date) -> int:
        """The goal that applied on the given day."""
        if not self.goals:
            return self.goal
        i = bisect.bisect_right([g[0] for g in self.goals], d.isoformat()) - 1
        return self.goals[max(i, 0)][1]

    @property
    def started(self) -> bool:
        return self.today >= self.start

    @property
    def earliest_entry_day(self) -> date:
        return max(self.start, self.today - timedelta(days=BACKFILL_DAYS))


def get_ctx(conn) -> Ctx:
    today = timeutil.today()
    ctx = Ctx(
        today=today,
        start=date.fromisoformat(db.get_setting(conn, "challenge_start")),
        goal=int(db.get_setting(conn, "goal") or DEFAULT_GOAL),
        name=db.get_setting(conn, "challenge_name") or DEFAULT_CHALLENGE_NAME,
        goals=db.goal_history(conn),
    )
    ctx.goal = ctx.goal_on(today)
    return ctx


def color_for(user_id: int) -> str:
    return COLORS[(user_id - 1) % len(COLORS)]


def daily_totals(conn, ctx: Ctx, user_id: int | None = None) -> dict[int, dict[date, int]]:
    sql = "SELECT user_id, day, SUM(count) AS total FROM entries WHERE day >= ? AND day <= ?"
    args: list = [ctx.start.isoformat(), ctx.today.isoformat()]
    if user_id is not None:
        sql += " AND user_id = ?"
        args.append(user_id)
    sql += " GROUP BY user_id, day"
    out: dict[int, dict[date, int]] = defaultdict(dict)
    for r in conn.execute(sql, args):
        out[r["user_id"]][date.fromisoformat(r["day"])] = r["total"]
    return out


def exercise_totals(conn, ctx: Ctx, user_id: int) -> dict[str, int]:
    """Total reps per exercise over the challenge, largest first (same day range as daily_totals)."""
    rows = conn.execute(
        "SELECT exercise, SUM(count) AS total FROM entries WHERE user_id = ? AND day >= ? AND day <= ? "
        "GROUP BY exercise ORDER BY total DESC",
        (user_id, ctx.start.isoformat(), ctx.today.isoformat()),
    )
    return {r["exercise"]: r["total"] for r in rows}


def pct(value: int, goal: int) -> int:
    return min(100, round(value * 100 / goal)) if goal else 100


def user_stats(totals: dict[date, int], ctx: Ctx) -> dict:
    t, g = ctx.today, ctx.goal
    today_total = totals.get(t, 0)
    done_days = sum(1 for d, v in totals.items() if v >= ctx.goal_on(d))
    # today counts toward "challenge days" only once it's met - the day isn't over yet
    counted = max(0, (t - ctx.start).days + (1 if today_total >= g else 0)) if ctx.started else 0
    return {
        "today": today_total,
        "done_today": today_total >= g,
        "remaining": max(0, g - today_total),
        "pct": pct(today_total, g),
        "total": sum(totals.values()),
        "done_days": done_days,
        "counted": counted,
    }


def active_users(conn):
    return conn.execute("SELECT * FROM users WHERE active = 1 ORDER BY display_name COLLATE NOCASE").fetchall()


def compute_all(conn, ctx: Ctx) -> list[dict]:
    totals = daily_totals(conn, ctx)
    return [
        {"id": u["id"], "username": u["username"], "name": u["display_name"], "color": color_for(u["id"])}
        | user_stats(totals.get(u["id"], {}), ctx)
        for u in active_users(conn)
    ]


def _state(d: date, v: int, ctx: Ctx) -> str:
    if d < ctx.start or d > ctx.today:
        return "out"
    if v >= ctx.goal_on(d):
        return "done"
    return "part" if v > 0 else "none"


def week_grid(conn, ctx: Ctx, offset: int, me_id: int) -> dict:
    this_monday = ctx.today - timedelta(days=ctx.today.weekday())
    first_monday = ctx.start - timedelta(days=ctx.start.weekday())
    min_offset = min(0, -((this_monday - first_monday).days // 7))
    offset = max(min_offset, min(0, offset))
    monday = this_monday + timedelta(weeks=offset)
    days = [monday + timedelta(days=i) for i in range(7)]
    totals = daily_totals(conn, ctx)
    users = sorted(active_users(conn), key=lambda u: (u["id"] != me_id, u["display_name"].lower()))
    rows = []
    for u in users:
        cells = []
        ut = totals.get(u["id"], {})
        for d in days:
            v = ut.get(d, 0)
            st = _state(d, v, ctx)
            cells.append({"v": v, "state": st, "pct": pct(v, ctx.goal_on(d)), "title": f"{timeutil.fmt_date(d)}: {v}"})
        rows.append({"username": u["username"], "name": u["display_name"], "color": color_for(u["id"]), "cells": cells, "me": u["id"] == me_id})
    return {
        "days": [
            {"short": timeutil.WEEKDAYS_SHORT[d.weekday()], "num": d.day, "today": d == ctx.today} for d in days
        ],
        "rows": rows,
        "label": "Tento týden" if offset == 0 else ("Minulý týden" if offset == -1 else f"{timeutil.fmt_date(days[0])} – {timeutil.fmt_date(days[-1])}"),
        "range": f"{timeutil.fmt_date(days[0])} – {timeutil.fmt_date(days[-1])}",
        "prev": offset - 1 if monday > first_monday else None,
        "next": offset + 1 if offset < 0 else None,
    }


def heatmap(totals: dict[date, int], ctx: Ctx, weeks: int = 26) -> dict:
    end = ctx.today
    first = min(end, max(ctx.start, end - timedelta(days=weeks * 7 - 1)))
    d = first - timedelta(days=first.weekday())
    grid_end = end + timedelta(days=6 - end.weekday())
    cols = []
    while d <= grid_end:
        col = []
        for _ in range(7):
            v = totals.get(d, 0)
            col.append({"title": f"{timeutil.fmt_date(d)}: {v}", "state": _state(d, v, ctx), "today": d == end})
            d += ONE
        cols.append(col)
    return {"cols": cols}


def chart(totals: dict[date, int], ctx: Ctx, days: int = 30) -> dict:
    W, H = 300, 120
    end = ctx.today
    first = max(ctx.start, end - timedelta(days=days - 1))
    ds = []
    d = first
    while d <= end:
        ds.append(d)
        d += ONE
    vals = [totals.get(x, 0) for x in ds]
    top = max(max(vals, default=0), ctx.goal) * 1.15 or 1
    bw = W / max(len(ds), 1)
    bars = []
    for i, (x, v) in enumerate(zip(ds, vals)):
        h = v / top * H
        bars.append(
            {
                "x": round(i * bw + bw * 0.18, 2),
                "w": round(bw * 0.64, 2),
                "y": round(H - h, 2),
                "h": round(h, 2),
                "done": v >= ctx.goal_on(x),
                "title": f"{timeutil.fmt_date(x)}: {v}",
                "v": v,
                "goal": ctx.goal_on(x),
                "label": timeutil.day_label(x, end),
            }
        )
    ticks = [{"label": 0, "by": 0}, {"label": ctx.goal, "by": round(ctx.goal / top * 100, 2)}]
    return {
        "ticks": ticks,
        "W": W,
        "H": H,
        "bars": bars,
        "goal_y": round(H - ctx.goal / top * H, 2),
        "first": timeutil.fmt_date(ds[0]) if ds else "",
    }
