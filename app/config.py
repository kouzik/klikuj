import os
from pathlib import Path

DATA_DIR = Path(os.environ.get("DATA_DIR", "./data")).resolve()
DB_PATH = DATA_DIR / "klikuj.db"
VAPID_PRIVATE_KEY_PATH = DATA_DIR / "vapid_private.pem"

APP_TIMEZONE = os.environ.get("APP_TIMEZONE", "Europe/Prague")
ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "admin")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
# Contact passed to push services (Apple requires a valid mailto: or https: URL)
VAPID_SUBJECT = os.environ.get("VAPID_SUBJECT", "mailto:klikuj@example.com")
SESSION_DAYS = int(os.environ.get("SESSION_DAYS", "180"))
# auto = secure cookie when the request came over HTTPS (cloudflared sends X-Forwarded-Proto)
COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "auto").lower()

COOKIE_NAME = "klikuj_session"
DEFAULT_GOAL = 50
DEFAULT_CHALLENGE_NAME = "Kliková výzva"
BACKFILL_DAYS = 3
MAX_ENTRY = 1000
QUICK_COUNT_SLOTS = 4  # quick-add buttons per user (the goal button comes on top)
DEFAULT_QUICK_COUNTS = (5, 10, 20, 25)
LATE_REMINDER_TIME = "22:00"
REMINDER_WINDOW_MIN = 30
