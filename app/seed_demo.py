"""Populate the database with demo users and made-up data.

Run inside the container:  docker compose exec klikuj python -m app.seed_demo [--reset]
All demo users have the password "demo"; "tomas" is the admin.
"""
import random
import sys
from datetime import datetime, time, timedelta, timezone

from . import auth, db, timeutil

PEOPLE = [
    # username, name, reliability, range when met, admin
    ("tomas", "Tomáš", 0.92, (50, 90), True),
    ("petr", "Petr", 0.97, (55, 130), False),
    ("jana", "Jana", 0.85, (50, 70), False),
    ("martin", "Martin", 0.6, (50, 65), False),
    ("eva", "Eva", 0.8, (50, 110), False),
    ("lukas", "Lukáš", 0.45, (50, 60), False),
]
DAYS = 45


def split(total: int) -> list[int]:
    parts = []
    while total > 0:
        p = min(total, random.choice([10, 12, 15, 20, 20, 25, 30]))
        parts.append(p)
        total -= p
    return parts


def ts(day, hour: float) -> str:
    h = int(hour)
    m = int((hour - h) * 60)
    local = datetime.combine(day, time(h, m), tzinfo=timeutil.TZ)
    return local.astimezone(timezone.utc).isoformat(timespec="seconds")


def main() -> None:
    reset = "--reset" in sys.argv
    random.seed(7)
    db.init_db()
    conn = db.connect()
    today = timeutil.today()
    now = timeutil.now_local()
    start = today - timedelta(days=DAYS)

    if conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0] and not reset:
        print("V databázi už jsou záznamy. Pro přepsání spusť s --reset.")
        return
    conn.execute("DELETE FROM entries")
    db.set_setting(conn, "challenge_start", start.isoformat())
    db.set_setting(conn, "challenge_name", "Prosincová kliková výzva")

    for username, name, reliability, (lo, hi), is_admin in PEOPLE:
        row = conn.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone()
        if row:
            uid = row["id"]
            conn.execute(
                "UPDATE users SET display_name = ?, password_hash = ?, is_admin = ?, active = 1 WHERE id = ?",
                (name, auth.hash_password("demo"), int(is_admin), uid),
            )
        else:
            uid = auth.create_user(conn, username, name, "demo", is_admin)

        d = start
        while d < today:
            total = random.randint(lo, hi) if random.random() < reliability else random.choice([0, 0, random.randint(10, 45)])
            hour = random.uniform(6.5, 21.5)
            for part in split(total):
                conn.execute(
                    "INSERT INTO entries(user_id, day, count, created_at) VALUES (?, ?, ?, ?)",
                    (uid, d.isoformat(), part, ts(d, min(hour, 23.9))),
                )
                hour += random.uniform(0.2, 2.5)
            d += timedelta(days=1)

        # today - in progress, only up to the current time
        if username != "tomas":
            today_total = random.choice([0, 20, 35, 50, 60, 75])
            max_hour = max(6.0, now.hour + now.minute / 60 - 0.2)
            hour = random.uniform(6.0, max_hour)
            for part in split(today_total):
                if hour > max_hour:
                    break
                conn.execute(
                    "INSERT INTO entries(user_id, day, count, created_at) VALUES (?, ?, ?, ?)",
                    (uid, today.isoformat(), part, ts(today, hour)),
                )
                hour += random.uniform(0.1, (max_hour - hour) / 2 + 0.1)
    # we don't need the bootstrap "admin" account in the demo - tomas is the admin
    conn.execute("UPDATE users SET active = 0 WHERE username = 'admin'")
    conn.commit()
    print(f"Hotovo: {len(PEOPLE)} uživatelů, výzva od {start}. Heslo všech: demo")


if __name__ == "__main__":
    main()
