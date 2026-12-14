import asyncio
import base64
import json
import logging
import os
from datetime import timedelta
from urllib.parse import urlsplit

import requests
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from pywebpush import WebPushException, webpush

from . import db, stats, timeutil
from .config import LATE_REMINDER_TIME, REMINDER_WINDOW_MIN, VAPID_PRIVATE_KEY_PATH, VAPID_SUBJECT
from .texts import reps

log = logging.getLogger("klikuj.push")

PUSH_TIMEOUT = 10  # seconds
MAX_ENDPOINT_LEN = 1024
# Only real browser push services - otherwise the server could be made to send requests anywhere (even the home network).
ALLOWED_PUSH_HOSTS = (
    "fcm.googleapis.com",
    "android.googleapis.com",
    "updates.push.services.mozilla.com",
    "push.services.mozilla.com",
    ".push.apple.com",
    ".notify.windows.com",
)


def is_allowed_endpoint(endpoint: str) -> bool:
    if not isinstance(endpoint, str) or len(endpoint) > MAX_ENDPOINT_LEN:
        return False
    try:
        parts = urlsplit(endpoint)
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or parts.port not in (None, 443) or parts.username or parts.password:
        return False
    return any(host == h.lstrip(".") or (h.startswith(".") and host.endswith(h)) for h in ALLOWED_PUSH_HOSTS)


def _b64len(v: str) -> int:
    try:
        return len(base64.urlsafe_b64decode(v + "=" * (-len(v) % 4)))
    except (ValueError, TypeError):
        return -1


def keys_valid(p256dh: str, auth: str) -> bool:
    """p256dh = valid uncompressed P-256 point (65 B), auth = 16 B."""
    if _b64len(p256dh) != 65 or _b64len(auth) != 16:
        return False
    try:
        raw = base64.urlsafe_b64decode(p256dh + "=" * (-len(p256dh) % 4))
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), raw)
        return True
    except ValueError:
        return False


def _session() -> requests.Session:
    s = requests.Session()
    s.max_redirects = 0  # push services don't redirect; a redirect means something is wrong
    return s


def ensure_vapid() -> str:
    """Generate the VAPID key (if missing) and return the public key as base64url."""
    path = VAPID_PRIVATE_KEY_PATH
    if not path.exists():
        key = ec.generate_private_key(ec.SECP256R1())
        path.write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        os.chmod(path, 0o600)
        log.warning("Vygenerován nový VAPID klíč %s – zálohuj ho spolu s databází.", path)
    key = serialization.load_pem_private_key(path.read_bytes(), password=None)
    raw = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def send_to_user(conn, user_id: int, title: str, body: str, url: str = "/") -> tuple[int, int]:
    """Send a notification to all of the user's devices.

    No DB transaction is open during the network requests (otherwise a slow push service
    would lock the database for everyone). Invalid subscriptions are deleted at the end in one short transaction.
    """
    subs = conn.execute("SELECT id, endpoint, p256dh, auth FROM push_subscriptions WHERE user_id = ?", (user_id,)).fetchall()
    payload = json.dumps({"title": title, "body": body, "url": url})
    sent = failed = 0
    dead: list[int] = []
    session = _session()
    for s in subs:
        if not is_allowed_endpoint(s["endpoint"]) or not keys_valid(s["p256dh"], s["auth"]):
            dead.append(s["id"])
            continue
        try:
            webpush(
                subscription_info={"endpoint": s["endpoint"], "keys": {"p256dh": s["p256dh"], "auth": s["auth"]}},
                data=payload,
                vapid_private_key=str(VAPID_PRIVATE_KEY_PATH),
                vapid_claims={"sub": VAPID_SUBJECT},
                ttl=3600,
                timeout=PUSH_TIMEOUT,
                requests_session=session,
            )
            sent += 1
        except WebPushException as e:
            failed += 1
            status = e.response.status_code if e.response is not None else None
            # 404/410 = subscription gone, 401/403 = VAPID key mismatch (e.g. after losing the volume)
            if status in (401, 403, 404, 410):
                dead.append(s["id"])
                log.info("Odstraňuji neplatnou push subscription %s (HTTP %s)", s["id"], status)
            else:
                log.warning("Push selhal pro uživatele %s: HTTP %s", user_id, status)
        except requests.RequestException as e:
            failed += 1
            log.warning("Push selhal pro uživatele %s: %s", user_id, type(e).__name__)
        except Exception:  # noqa: BLE001
            failed += 1
            log.exception("Push selhal pro uživatele %s", user_id)
    session.close()
    if dead:
        conn.executemany("DELETE FROM push_subscriptions WHERE id = ?", [(i,) for i in dead])
        conn.commit()
    return sent, failed


def _scheduled_today(now, hhmm: str):
    try:
        h, m = (int(x) for x in hhmm.split(":"))
        return now.replace(hour=h, minute=m, second=0, microsecond=0)
    except ValueError:
        return None


def _in_window(now, hhmm: str) -> bool:
    start = _scheduled_today(now, hhmm)
    return start is not None and start <= now < start + timedelta(minutes=REMINDER_WINDOW_MIN)


def _mark(conn, column: str, user_id: int, day: str) -> None:
    # Mark BEFORE sending: if the process crashes midway, better to miss one reminder
    # than to resend it every 30 s.
    conn.execute(f"UPDATE users SET {column} = ? WHERE id = ?", (day, user_id))
    conn.commit()


def check_reminders() -> None:
    now = timeutil.now_local()
    conn = db.connect()
    try:
        ctx = stats.get_ctx(conn)
        if not ctx.started:
            return
        today_s = ctx.today.isoformat()
        users = conn.execute(
            "SELECT * FROM users u WHERE active = 1 AND reminder_enabled = 1 "
            "AND EXISTS (SELECT 1 FROM push_subscriptions p WHERE p.user_id = u.id)"
        ).fetchall()
        if not users:
            return
        totals = stats.daily_totals(conn, ctx)
        for u in users:
            st = stats.user_stats(totals.get(u["id"], {}), ctx)
            if st["done_today"]:
                continue
            if u["last_reminder_day"] != today_s and _in_window(now, u["reminder_time"]):
                _mark(conn, "last_reminder_day", u["id"], today_s)
                if st["today"] == 0:
                    body = f"Dneska ještě nic. Dáš {ctx.goal} {reps(ctx.goal, u['exercise'])}?"
                else:
                    body = f"Máš {st['today']}/{ctx.goal}, chybí ještě {st['remaining']} {reps(st['remaining'], u['exercise'])}."
                send_to_user(conn, u["id"], "Klikuj 💪", body)
            elif (
                u["reminder_late_enabled"]
                and u["last_late_reminder_day"] != today_s
                # if the main reminder is set late, the "last chance" would arrive right after/before it
                and u["reminder_time"] < "21:30"
                and _in_window(now, LATE_REMINDER_TIME)
            ):
                _mark(conn, "last_late_reminder_day", u["id"], today_s)
                body = f"Do půlnoci chybí ještě {st['remaining']} {reps(st['remaining'], u['exercise'])}."
                send_to_user(conn, u["id"], "Ještě to stihneš ⏰", body)
    finally:
        conn.close()


async def reminder_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(check_reminders)
        except Exception:  # noqa: BLE001
            log.exception("Chyba v plánovači připomínek")
        await asyncio.sleep(30)
