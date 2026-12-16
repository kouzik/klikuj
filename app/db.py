import sqlite3

from . import timeutil
from .config import DATA_DIR, DB_PATH, DEFAULT_CHALLENGE_NAME, DEFAULT_GOAL

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
    display_name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    is_admin INTEGER NOT NULL DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    reminder_enabled INTEGER NOT NULL DEFAULT 1,
    reminder_time TEXT NOT NULL DEFAULT '20:00',
    reminder_late_enabled INTEGER NOT NULL DEFAULT 0,
    last_reminder_day TEXT,
    last_late_reminder_day TEXT
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS entries (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    day TEXT NOT NULL,
    count INTEGER NOT NULL CHECK (count > 0),
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_entries_day ON entries(day);
CREATE INDEX IF NOT EXISTS idx_entries_user_day ON entries(user_id, day);
CREATE INDEX IF NOT EXISTS idx_entries_created ON entries(created_at);
CREATE TABLE IF NOT EXISTS push_subscriptions (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    endpoint TEXT NOT NULL UNIQUE,
    p256dh TEXT NOT NULL,
    auth TEXT NOT NULL,
    user_agent TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def connect() -> sqlite3.Connection:
    # Each request gets its own connection; FastAPI may use it from a different thread.
    conn = sqlite3.connect(DB_PATH, timeout=10, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 10000")
    return conn


# Migrations: each item runs once; the version is tracked in PRAGMA user_version.
# ALWAYS append new schema changes to the end of the list; never modify existing ones.
MIGRATIONS: list[str] = [
    # 1: daily goal history - a goal change applies only from that day onward
    """
    CREATE TABLE IF NOT EXISTS goal_history (
        day TEXT PRIMARY KEY,
        goal INTEGER NOT NULL CHECK (goal > 0)
    );
    INSERT OR IGNORE INTO goal_history(day, goal)
        SELECT '0001-01-01', CAST(value AS INTEGER) FROM settings WHERE key = 'goal';
    """,
    # 2: per-user quick-add buttons (comma-separated; NULL = defaults)
    """
    ALTER TABLE users ADD COLUMN quick_counts TEXT;
    """,
    # 3: overview shows the push-up count on my own completed days instead of a tick (opt-in)
    """
    ALTER TABLE users ADD COLUMN show_done_count INTEGER NOT NULL DEFAULT 0;
    """,
    # 4: which exercise the user does now ('kliky' / 'drepy'); new entries are logged with it
    """
    ALTER TABLE users ADD COLUMN exercise TEXT NOT NULL DEFAULT 'kliky';
    """,
    # 5: each entry remembers the exercise it was logged as, so switching exercise doesn't rewrite history
    """
    ALTER TABLE entries ADD COLUMN exercise TEXT NOT NULL DEFAULT 'kliky';
    UPDATE entries SET exercise = (SELECT u.exercise FROM users u WHERE u.id = entries.user_id);
    """,
]


def init_db() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = connect()
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA)
        defaults = {
            "goal": str(DEFAULT_GOAL),
            "challenge_start": timeutil.today().isoformat(),
            "challenge_name": DEFAULT_CHALLENGE_NAME,
        }
        for k, v in defaults.items():
            conn.execute("INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)", (k, v))
        conn.commit()
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        for i, sql in enumerate(MIGRATIONS[version:], start=version + 1):
            conn.executescript("BEGIN;" + sql + f"PRAGMA user_version = {i}; COMMIT;")
    finally:
        conn.close()


def get_setting(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO settings(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def set_goal(conn: sqlite3.Connection, goal: int, from_day: str) -> None:
    """A new goal applies from from_day (inclusive) onward; earlier days keep their goal."""
    set_setting(conn, "goal", str(goal))
    conn.execute(
        "INSERT INTO goal_history(day, goal) VALUES (?, ?) ON CONFLICT(day) DO UPDATE SET goal = excluded.goal",
        (from_day, goal),
    )


def goal_history(conn: sqlite3.Connection) -> list[tuple[str, int]]:
    return [(r["day"], r["goal"]) for r in conn.execute("SELECT day, goal FROM goal_history ORDER BY day")]
