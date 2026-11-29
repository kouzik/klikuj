import hashlib
import hmac
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone

from . import timeutil
from .config import SESSION_DAYS

_N, _R, _P = 2**14, 8, 1


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=32)
    return f"scrypt${_N}${_R}${_P}${salt.hex()}${h.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        alg, n, r, p, salt, h = stored.split("$")
        if alg != "scrypt":
            return False
        calc = hashlib.scrypt(
            password.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p), dklen=32
        )
        return hmac.compare_digest(calc.hex(), h)
    except (ValueError, TypeError):
        return False


def random_password() -> str:
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"
    return "".join(secrets.choice(alphabet) for _ in range(8))


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_user(conn, username, display_name, password, is_admin=False) -> int:
    cur = conn.execute(
        "INSERT INTO users(username, display_name, password_hash, is_admin, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (username, display_name, hash_password(password), int(is_admin), timeutil.utcnow_iso()),
    )
    return cur.lastrowid


def create_session(conn: sqlite3.Connection, user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    expires = datetime.now(timezone.utc) + timedelta(days=SESSION_DAYS)
    conn.execute(
        "INSERT INTO sessions(token_hash, user_id, expires_at) VALUES (?, ?, ?)",
        (_hash_token(token), user_id, expires.isoformat(timespec="seconds")),
    )
    conn.execute("DELETE FROM sessions WHERE expires_at < ?", (timeutil.utcnow_iso(),))
    conn.commit()
    return token


def delete_session(conn: sqlite3.Connection, token: str) -> None:
    conn.execute("DELETE FROM sessions WHERE token_hash = ?", (_hash_token(token),))
    conn.commit()


def user_from_token(conn: sqlite3.Connection, token: str):
    return conn.execute(
        "SELECT u.* FROM sessions s JOIN users u ON u.id = s.user_id "
        "WHERE s.token_hash = ? AND s.expires_at > ? AND u.active = 1",
        (_hash_token(token), timeutil.utcnow_iso()),
    ).fetchone()


def delete_other_sessions(conn: sqlite3.Connection, user_id: int, keep_token: str) -> None:
    conn.execute(
        "DELETE FROM sessions WHERE user_id = ? AND token_hash != ?", (user_id, _hash_token(keep_token or ""))
    )
