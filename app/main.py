import asyncio
import base64
import hashlib
import hmac
import json
import logging
import re
import secrets
import time
from contextlib import asynccontextmanager
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlencode

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import auth, db, push, quick_counts, stats, timeutil
from .config import (
    ADMIN_PASSWORD,
    ADMIN_USERNAME,
    BACKFILL_DAYS,
    COOKIE_NAME,
    COOKIE_SECURE,
    DATA_DIR,
    LATE_REMINDER_TIME,
    MAX_ENTRY,
    SESSION_DAYS,
)
from .texts import EXERCISES, exercise_label, normalize_exercise, reps, reps_acc, reps_gen

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("klikuj")


class _NoHealthz(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return "/healthz" not in record.getMessage()


logging.getLogger("uvicorn.access").addFilter(_NoHealthz())

BASE = Path(__file__).parent
STATIC = BASE / "static"
ASSET_VERSION = str(int(time.time()))
USERNAME_RE = re.compile(r"^[a-z0-9_.-]{2,32}$")
TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
MAX_BODY = 64 * 1024
MAX_SUBS_PER_USER = 5
FLASH_COOKIE = "klikuj_flash"

STATE: dict = {}


def _load_secret() -> bytes:
    path = DATA_DIR / "secret.key"
    if not path.exists():
        path.write_bytes(secrets.token_bytes(32))
        path.chmod(0o600)
    return path.read_bytes()


def bootstrap_admin() -> None:
    conn = db.connect()
    try:
        if conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
            pw = ADMIN_PASSWORD or auth.random_password()
            auth.create_user(conn, ADMIN_USERNAME, ADMIN_USERNAME.capitalize(), pw, is_admin=True)
            conn.commit()
            if ADMIN_PASSWORD:
                log.warning("Vytvořen admin účet '%s' (heslo z ADMIN_PASSWORD).", ADMIN_USERNAME)
            else:
                log.warning("Vytvořen admin účet '%s' s heslem: %s  (změň si ho v Nastavení)", ADMIN_USERNAME, pw)
    finally:
        conn.close()


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    bootstrap_admin()
    STATE["secret"] = _load_secret()
    STATE["vapid_public_key"] = push.ensure_vapid()
    task = asyncio.create_task(push.reminder_loop())
    yield
    task.cancel()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=STATIC), name="static")
templates = Jinja2Templates(directory=BASE / "templates")
templates.env.globals["fmt_date"] = timeutil.fmt_date
templates.env.globals["reps"] = reps
templates.env.globals["reps_gen"] = reps_gen
templates.env.globals["reps_acc"] = reps_acc


def _is_json_path(path: str) -> bool:
    return path.startswith(("/api/", "/push/"))


# ---------- middleware: security headers, CSRF, size limit ----------

CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
    "connect-src 'self'; manifest-src 'self'; worker-src 'self'; frame-ancestors 'none'; "
    "base-uri 'none'; form-action 'self'; object-src 'none'"
)


@app.middleware("http")
async def security_middleware(request: Request, call_next):
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        # CSRF: browsers send Sec-Fetch-Site; reject foreign sites (including sibling subdomains).
        site = request.headers.get("sec-fetch-site")
        if site in ("cross-site", "same-site"):
            return PlainTextResponse("Forbidden", status_code=403)
        try:
            if int(request.headers.get("content-length") or 0) > MAX_BODY:
                return PlainTextResponse("Request too large", status_code=413)
        except ValueError:
            return PlainTextResponse("Bad request", status_code=400)

    response = await call_next(request)
    h = response.headers
    h.setdefault("Content-Security-Policy", CSP)
    h.setdefault("X-Content-Type-Options", "nosniff")
    h.setdefault("X-Frame-Options", "DENY")
    h.setdefault("Referrer-Policy", "same-origin")
    h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    if not request.url.path.startswith("/static/"):
        # authenticated pages must never end up in any cache (not even on Cloudflare)
        h.setdefault("Cache-Control", "private, no-store")
    return response


# ---------- dependencies ----------


def get_db():
    conn = db.connect()
    try:
        yield conn
    finally:
        conn.close()


class LoginRequired(Exception):
    pass


def current_user(request: Request, conn=Depends(get_db)):
    token = request.cookies.get(COOKIE_NAME)
    user = auth.user_from_token(conn, token) if token else None
    if not user:
        raise LoginRequired()
    return user


def admin_user(user=Depends(current_user)):
    if not user["is_admin"]:
        raise HTTPException(status_code=403, detail="Tahle stránka je jen pro admina.")
    return user


# ---------- error pages ----------


@app.exception_handler(LoginRequired)
async def _login_required(request: Request, exc: LoginRequired):
    if _is_json_path(request.url.path):
        return JSONResponse({"error": "login"}, status_code=401)
    return RedirectResponse("/login", status_code=303)


ERROR_TEXTS = {
    403: "Sem nemáš přístup.",
    404: "Tahle stránka neexistuje.",
    405: "Tohle se takhle dělat nedá.",
    422: "Formulář nebyl vyplněný správně.",
    500: "Něco se pokazilo. Zkus to prosím za chvíli znovu.",
}


def _error_page(request: Request, status: int, message: str | None = None):
    if _is_json_path(request.url.path):
        return JSONResponse({"error": status}, status_code=status)
    text = message if message and status != 500 else ERROR_TEXTS.get(status, ERROR_TEXTS[500])
    return templates.TemplateResponse(
        request, "error.html", {"user": None, "v": ASSET_VERSION, "status": status, "message": text}, status_code=status
    )


@app.exception_handler(StarletteHTTPException)
async def _http_error(request: Request, exc: StarletteHTTPException):
    detail = exc.detail if isinstance(exc.detail, str) and exc.status_code in (403, 404) and exc.detail not in ("Not Found", "Forbidden") else None
    return _error_page(request, exc.status_code, detail)


@app.exception_handler(RequestValidationError)
async def _validation_error(request: Request, exc: RequestValidationError):
    return _error_page(request, 422)


@app.exception_handler(Exception)
async def _server_error(request: Request, exc: Exception):
    log.exception("Neošetřená chyba na %s", request.url.path)
    return _error_page(request, 500)


# ---------- flash messages (signed cookie - can't be forged via a link) ----------


def _sign(data: bytes) -> str:
    return hmac.new(STATE["secret"], data, hashlib.sha256).hexdigest()[:32]


def _flash_value(kind: str, text: str) -> str:
    raw = base64.urlsafe_b64encode(json.dumps({"k": kind, "t": text}).encode()).decode()
    return f"{raw}.{_sign(raw.encode())}"


def _read_flash(request: Request) -> dict | None:
    val = request.cookies.get(FLASH_COOKIE)
    if not val or "." not in val:
        return None
    raw, sig = val.rsplit(".", 1)
    if not hmac.compare_digest(sig, _sign(raw.encode())):
        return None
    try:
        data = json.loads(base64.urlsafe_b64decode(raw.encode()))
        return {"kind": data["k"], "text": str(data["t"])[:200]}
    except (ValueError, KeyError, TypeError):
        return None


def _cookie_secure(request: Request) -> bool:
    if COOKIE_SECURE in ("1", "true", "yes"):
        return True
    if COOKIE_SECURE in ("0", "false", "no"):
        return False
    return request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"


def render(request: Request, name: str, user=None, status_code: int = 200, **ctx):
    flash = _read_flash(request)
    base = {
        "user": user,
        "vapid_public_key": STATE.get("vapid_public_key", ""),
        "v": ASSET_VERSION,
        "ok": flash["text"] if flash and flash["kind"] == "ok" else None,
        "err": flash["text"] if flash and flash["kind"] == "err" else None,
    }
    resp = templates.TemplateResponse(request, name, base | ctx, status_code=status_code)
    if request.cookies.get(FLASH_COOKIE):
        resp.delete_cookie(FLASH_COOKIE, path="/")
    return resp


def redirect(path: str, request: Request | None = None, ok: str | None = None, err: str | None = None, **params) -> RedirectResponse:
    params = {k: v for k, v in params.items() if v}
    sep = "&" if "?" in path else "?"
    resp = RedirectResponse(path + (sep + urlencode(params) if params else ""), status_code=303)
    if ok or err:
        resp.set_cookie(
            FLASH_COOKIE,
            _flash_value("ok" if ok else "err", ok or err),
            max_age=60,
            path="/",
            httponly=True,
            samesite="lax",
            secure=_cookie_secure(request) if request else False,
        )
    return resp


def safe_next(nxt: str | None, default: str = "/") -> str:
    if nxt and nxt.startswith("/") and not nxt.startswith("//") and "\\" not in nxt:
        return nxt
    return default


# ---------- PWA ----------


@app.get("/sw.js", include_in_schema=False)
def service_worker():
    return FileResponse(STATIC / "sw.js", media_type="text/javascript", headers={"Cache-Control": "no-cache"})


@app.get("/manifest.webmanifest", include_in_schema=False)
def manifest():
    return FileResponse(STATIC / "manifest.webmanifest", media_type="application/manifest+json", headers={"Cache-Control": "no-cache"})


@app.get("/healthz", include_in_schema=False)
def healthz():
    return {"ok": True}


# ---------- login ----------

# Failed-attempt limits: per user (against password guessing) and per IP (against trying many usernames).
LOGIN_WINDOW = 15 * 60
MAX_FAILS_PER_USER = 10
MAX_FAILS_PER_IP = 30
_fails_user: dict[str, list[float]] = {}
_fails_ip: dict[str, list[float]] = {}
_DUMMY_HASH = auth.hash_password(secrets.token_hex(8))


def _client_ip(request: Request) -> str:
    # CF-Connecting-IP is set by Cloudflare. We trust it only because the app port isn't published -
    # it's reachable only through the tunnel (see docker-compose.yml).
    return request.headers.get("cf-connecting-ip") or (request.client.host if request.client else "?")


def _recent(store: dict[str, list[float]], key: str, now: float) -> list[float]:
    if len(store) > 5000:  # cleanup so the dict doesn't grow without bound
        for k in [k for k, v in store.items() if not v or now - v[-1] > LOGIN_WINDOW]:
            store.pop(k, None)
    lst = [t for t in store.get(key, []) if now - t < LOGIN_WINDOW]
    store[key] = lst
    return lst


@app.get("/login")
def login_page(request: Request, conn=Depends(get_db)):
    token = request.cookies.get(COOKIE_NAME)
    if token and auth.user_from_token(conn, token):
        return redirect("/")
    return render(request, "login.html")


@app.post("/login")
def login(request: Request, username: str = Form(""), password: str = Form(""), conn=Depends(get_db)):
    now = time.time()
    uname = username.strip().lower()[:64]
    ip = _client_ip(request)
    if len(_recent(_fails_user, uname, now)) >= MAX_FAILS_PER_USER or len(_recent(_fails_ip, ip, now)) >= MAX_FAILS_PER_IP:
        return render(request, "login.html", error="Moc neúspěšných pokusů. Zkus to za čtvrt hodiny.", username=username, status_code=429)

    row = conn.execute("SELECT * FROM users WHERE username = ? AND active = 1", (uname,)).fetchone()
    # hash even for a nonexistent username so the response time doesn't differ
    ok = auth.verify_password(password[:256], row["password_hash"] if row else _DUMMY_HASH) and row is not None
    if not ok:
        _fails_user[uname].append(now)
        _fails_ip[ip].append(now)
        log.info("Neúspěšné přihlášení pro '%s'", uname)
        return render(request, "login.html", error="Špatné jméno nebo heslo.", username=username, status_code=401)

    _fails_user.pop(uname, None)
    token = auth.create_session(conn, row["id"])
    resp = redirect("/")
    resp.set_cookie(
        COOKIE_NAME,
        token,
        max_age=SESSION_DAYS * 86400,
        httponly=True,
        samesite="lax",
        secure=_cookie_secure(request),
    )
    return resp


@app.post("/logout")
def logout(request: Request, conn=Depends(get_db)):
    token = request.cookies.get(COOKIE_NAME)
    if token:
        auth.delete_session(conn, token)
    resp = redirect("/login")
    resp.delete_cookie(COOKIE_NAME)
    return resp


# ---------- today ----------


@app.get("/")
def today_page(request: Request, day: str | None = None, user=Depends(current_user), conn=Depends(get_db)):
    ctx = stats.get_ctx(conn)
    everyone = stats.compute_all(conn, ctx)
    me = next((s for s in everyone if s["id"] == user["id"]), None)
    # no ranking: you first, then the rest alphabetically
    members = sorted(everyone, key=lambda s: (s["id"] != user["id"], s["name"].lower()))
    done_count = sum(1 for s in everyone if s["done_today"])

    my_totals = stats.daily_totals(conn, ctx, user["id"]).get(user["id"], {})
    day_options = []
    d = ctx.today
    while d >= ctx.earliest_entry_day:
        day_options.append({"iso": d.isoformat(), "label": timeutil.day_label(d, ctx.today), "total": my_totals.get(d, 0)})
        d -= timedelta(days=1)
    selected = day if day in {o["iso"] for o in day_options} else ctx.today.isoformat()

    # only your own entries for the selected day - for fixing a typo
    my_entries = conn.execute(
        "SELECT id, count FROM entries WHERE user_id = ? AND day = ? ORDER BY created_at, id",
        (user["id"], selected),
    ).fetchall()
    selected_label = timeutil.day_label(date.fromisoformat(selected), ctx.today)

    now = timeutil.now_local()
    return render(
        request,
        "today.html",
        user,
        nav="today",
        ctx=ctx,
        quick=quick_counts.load(user["quick_counts"]),
        me=me,
        members=members,
        done_count=done_count,
        day_options=day_options,
        selected=selected,
        my_entries=my_entries,
        selected_label=selected_label,
        next_url="/" if selected == ctx.today.isoformat() else f"/?day={selected}",
        heading=f"{timeutil.WEEKDAYS[now.weekday()].capitalize()} {timeutil.fmt_date(now.date())}",
    )


@app.get("/api/dnes")
def api_today(user=Depends(current_user), conn=Depends(get_db)):
    """Today's state of the group - the page polls it every few seconds."""
    ctx = stats.get_ctx(conn)
    everyone = stats.compute_all(conn, ctx)
    return {
        "day": ctx.today.isoformat(),
        "goal": ctx.goal,
        "me": user["id"],
        "done_count": sum(1 for s in everyone if s["done_today"]),
        "members": [{"id": s["id"], "today": s["today"], "pct": s["pct"], "done": s["done_today"]} for s in everyone],
    }


@app.post("/entries")
def add_entry(
    request: Request,
    add: str = Form(...),
    custom: str = Form(""),
    day: str = Form(...),
    user=Depends(current_user),
    conn=Depends(get_db),
):
    ctx = stats.get_ctx(conn)
    raw = custom.strip() if add == "custom" else add
    try:
        d = date.fromisoformat(day)
    except ValueError:
        return redirect("/", request, err="Neplatný den.")
    back = None if d == ctx.today else day
    try:
        count = int(raw)
    except ValueError:
        return redirect("/", request, day=back, err=f"Zadej počet {reps_gen(user['exercise'])}.")
    if not 1 <= count <= MAX_ENTRY:
        return redirect("/", request, day=back, err=f"Počet musí být mezi 1 a {MAX_ENTRY}.")
    if not ctx.started:
        return redirect("/", request, err=f"Výzva začíná {timeutil.fmt_date(ctx.start)}.")
    if not ctx.earliest_entry_day <= d <= ctx.today:
        return redirect("/", request, err=f"Zapsat jde jen dnešek a {BACKFILL_DAYS} dny zpět.")

    conn.execute(
        "INSERT INTO entries(user_id, day, count, created_at, exercise) VALUES (?, ?, ?, ?, ?)",
        (user["id"], d.isoformat(), count, timeutil.utcnow_iso(), normalize_exercise(user["exercise"])),
    )
    conn.commit()
    label = "" if d == ctx.today else f" ({timeutil.day_label(d, ctx.today)})"
    return redirect("/", request, day=back, ok=f"+{count} zapsáno{label}")


@app.post("/entries/{entry_id}/delete")
def delete_entry(request: Request, entry_id: int, next: str = Form("/"), user=Depends(current_user), conn=Depends(get_db)):
    ctx = stats.get_ctx(conn)
    target = safe_next(next)
    row = conn.execute("SELECT * FROM entries WHERE id = ?", (entry_id,)).fetchone()
    if not row:
        return redirect(target, request, err="Zápis už neexistuje.")
    d = date.fromisoformat(row["day"])
    can_delete = bool(user["is_admin"]) or (row["user_id"] == user["id"] and d >= ctx.today - timedelta(days=BACKFILL_DAYS))
    if not can_delete:
        return redirect(target, request, err="Tenhle zápis už smazat nejde.")
    conn.execute("DELETE FROM entries WHERE id = ?", (entry_id,))
    conn.commit()
    return redirect(target, request, ok=f"Zápis +{row['count']} smazán")


# ---------- weekly overview ----------


@app.get("/prehled")
def overview(request: Request, tyden: str = "0", user=Depends(current_user), conn=Depends(get_db)):
    ctx = stats.get_ctx(conn)
    try:
        offset = int(tyden)
    except ValueError:
        offset = 0
    offset = max(-1000, min(0, offset))  # week_grid will further clamp it to the challenge start
    grid = stats.week_grid(conn, ctx, offset, user["id"])
    return render(request, "overview.html", user, nav="overview", ctx=ctx, grid=grid)


@app.get("/zebricek")
def old_leaderboard():
    return redirect("/prehled")


# ---------- profile ----------


@app.get("/u/{username}")
def profile(request: Request, username: str, user=Depends(current_user), conn=Depends(get_db)):
    ctx = stats.get_ctx(conn)
    target = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
    if not target or (not target["active"] and not user["is_admin"]):
        raise HTTPException(status_code=404, detail="Tenhle člověk tu není.")
    totals = stats.daily_totals(conn, ctx, target["id"]).get(target["id"], {})
    return render(
        request,
        "profile.html",
        user,
        nav="profile" if target["id"] == user["id"] else "overview",
        ctx=ctx,
        target=target,
        color=stats.color_for(target["id"]),
        st=stats.user_stats(totals, ctx),
        by_exercise=stats.exercise_totals(conn, ctx, target["id"]),
        heat=stats.heatmap(totals, ctx),
        chart=stats.chart(totals, ctx),
        is_me=target["id"] == user["id"],
    )


@app.get("/profil")
def my_profile(user=Depends(current_user)):
    return redirect(f"/u/{user['username']}")


# ---------- settings ----------


@app.get("/nastaveni")
def settings_page(request: Request, user=Depends(current_user), conn=Depends(get_db)):
    sub_count = conn.execute("SELECT COUNT(*) FROM push_subscriptions WHERE user_id = ?", (user["id"],)).fetchone()[0]
    return render(request, "settings.html",
        user,
        nav="settings",
        sub_count=sub_count,
        late_time=LATE_REMINDER_TIME,
        quick=quick_counts.load(user["quick_counts"]),
        max_entry=MAX_ENTRY,
        exercises=[(k, v[0]) for k, v in EXERCISES.items()],
    )


@app.post("/nastaveni/pripominka")
def save_reminder(
    request: Request,
    reminder_enabled: str = Form(""),
    reminder_time: str = Form("20:00"),
    reminder_late_enabled: str = Form(""),
    user=Depends(current_user),
    conn=Depends(get_db),
):
    if not TIME_RE.match(reminder_time):
        return redirect("/nastaveni", request, err="Neplatný čas.")
    conn.execute(
        "UPDATE users SET reminder_enabled = ?, reminder_time = ?, reminder_late_enabled = ? WHERE id = ?",
        (int(bool(reminder_enabled)), reminder_time, int(bool(reminder_late_enabled)), user["id"]),
    )
    conn.commit()
    return redirect("/nastaveni", request, ok="Připomínka uložena")


@app.post("/nastaveni/tlacitka")
def save_quick_counts(
    request: Request,
    quick: list[str] = Form(default=[]),
    reset: str = Form(""),
    user=Depends(current_user),
    conn=Depends(get_db),
):
    if reset:
        stored, msg = None, "Rychlá tlačítka obnovena na výchozí"
    else:
        try:
            stored, msg = quick_counts.serialize(quick_counts.parse_form(quick)), "Rychlá tlačítka uložena"
        except ValueError as e:
            return redirect("/nastaveni", request, err=str(e))
    conn.execute("UPDATE users SET quick_counts = ? WHERE id = ?", (stored, user["id"]))
    conn.commit()
    return redirect("/nastaveni", request, ok=msg)


@app.post("/nastaveni/zobrazeni")
def save_display(
    request: Request,
    show_done_count: str = Form(""),
    user=Depends(current_user),
    conn=Depends(get_db),
):
    conn.execute("UPDATE users SET show_done_count = ? WHERE id = ?", (int(bool(show_done_count)), user["id"]))
    conn.commit()
    return redirect("/nastaveni", request, ok="Zobrazení uloženo")


@app.post("/nastaveni/cvik")
def save_exercise(
    request: Request,
    exercise: str = Form(""),
    user=Depends(current_user),
    conn=Depends(get_db),
):
    if exercise not in EXERCISES:
        return redirect("/nastaveni", request, err="Neznámý cvik.")
    conn.execute("UPDATE users SET exercise = ? WHERE id = ?", (exercise, user["id"]))
    conn.commit()
    return redirect("/nastaveni", request, ok=f"Tvůj cvik: {exercise_label(exercise)}")


@app.post("/nastaveni/heslo")
def change_password(
    request: Request,
    current: str = Form(""),
    new: str = Form(""),
    new2: str = Form(""),
    user=Depends(current_user),
    conn=Depends(get_db),
):
    if not auth.verify_password(current[:256], user["password_hash"]):
        return redirect("/nastaveni", request, err="Současné heslo nesedí.")
    if not 8 <= len(new) <= 256:
        return redirect("/nastaveni", request, err="Nové heslo musí mít aspoň 8 znaků.")
    if new != new2:
        return redirect("/nastaveni", request, err="Nová hesla se neshodují.")
    conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (auth.hash_password(new), user["id"]))
    # log out all other devices, keep the current one
    auth.delete_other_sessions(conn, user["id"], request.cookies.get(COOKIE_NAME, ""))
    conn.commit()
    return redirect("/nastaveni", request, ok="Heslo změněno, ostatní zařízení jsou odhlášená")


# ---------- push ----------


class PushKeys(BaseModel):
    p256dh: str = Field(min_length=1, max_length=200)
    auth: str = Field(min_length=1, max_length=100)


class PushSubscription(BaseModel):
    endpoint: str = Field(min_length=1, max_length=push.MAX_ENDPOINT_LEN)
    keys: PushKeys


class PushEndpoint(BaseModel):
    endpoint: str = Field(default="", max_length=push.MAX_ENDPOINT_LEN)


@app.post("/push/subscribe")
def push_subscribe(request: Request, sub: PushSubscription, user=Depends(current_user), conn=Depends(get_db)):
    if not push.is_allowed_endpoint(sub.endpoint):
        return JSONResponse({"error": "unsupported push service"}, status_code=400)
    if not push.keys_valid(sub.keys.p256dh, sub.keys.auth):
        return JSONResponse({"error": "invalid keys"}, status_code=400)
    conn.execute(
        "INSERT INTO push_subscriptions(user_id, endpoint, p256dh, auth, user_agent, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(endpoint) DO UPDATE SET "
        "user_id = excluded.user_id, p256dh = excluded.p256dh, auth = excluded.auth, user_agent = excluded.user_agent",
        (user["id"], sub.endpoint, sub.keys.p256dh, sub.keys.auth, request.headers.get("user-agent", "")[:300], timeutil.utcnow_iso()),
    )
    # at most a few devices per person - drop the oldest
    conn.execute(
        "DELETE FROM push_subscriptions WHERE user_id = ? AND id NOT IN "
        "(SELECT id FROM push_subscriptions WHERE user_id = ? ORDER BY created_at DESC, id DESC LIMIT ?)",
        (user["id"], user["id"], MAX_SUBS_PER_USER),
    )
    conn.commit()
    return {"ok": True}


@app.post("/push/unsubscribe")
def push_unsubscribe(body: PushEndpoint, user=Depends(current_user), conn=Depends(get_db)):
    conn.execute("DELETE FROM push_subscriptions WHERE endpoint = ? AND user_id = ?", (body.endpoint, user["id"]))
    conn.commit()
    return {"ok": True}


_last_test: dict[int, float] = {}


@app.post("/push/test")
def push_test(user=Depends(current_user), conn=Depends(get_db)):
    now = time.time()
    if now - _last_test.get(user["id"], 0) < 10:
        return JSONResponse({"error": "slow down"}, status_code=429)
    _last_test[user["id"]] = now
    sent, failed = push.send_to_user(conn, user["id"], "Klikuj 💪", "Testovací notifikace funguje!", "/nastaveni")
    return {"sent": sent, "failed": failed}


# ---------- admin ----------


def _admin_render(request: Request, user, conn, **extra):
    ctx = stats.get_ctx(conn)
    users = conn.execute(
        "SELECT u.*, (SELECT COUNT(*) FROM push_subscriptions p WHERE p.user_id = u.id) AS subs "
        "FROM users u ORDER BY u.active DESC, u.display_name COLLATE NOCASE"
    ).fetchall()
    return render(request, "admin.html", user, nav="settings", ctx=ctx, users=users, max_goal=MAX_ENTRY, **extra)


@app.get("/admin")
def admin_page(request: Request, user=Depends(admin_user), conn=Depends(get_db)):
    return _admin_render(request, user, conn)


@app.post("/admin/uzivatele")
def admin_create_user(
    request: Request,
    username: str = Form(""),
    display_name: str = Form(""),
    password: str = Form(""),
    user=Depends(admin_user),
    conn=Depends(get_db),
):
    username = username.strip().lower()
    display_name = display_name.strip() or username
    if not USERNAME_RE.match(username):
        return _admin_render(request, user, conn, error="Uživatelské jméno: 2–32 znaků, malá písmena, číslice, . _ -")
    if password and not 8 <= len(password) <= 256:
        return _admin_render(request, user, conn, error="Heslo musí mít aspoň 8 znaků (nebo nech pole prázdné).")
    if conn.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
        return _admin_render(request, user, conn, error=f"Uživatel {username} už existuje.")
    pw = password or auth.random_password()
    auth.create_user(conn, username, display_name[:40], pw)
    conn.commit()
    return _admin_render(request, user, conn, credentials={"username": username, "password": pw, "action": "vytvořen"})


@app.post("/admin/uzivatele/{uid}/reset")
def admin_reset_password(request: Request, uid: int, user=Depends(admin_user), conn=Depends(get_db)):
    target = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
    if not target:
        raise HTTPException(status_code=404)
    pw = auth.random_password()
    conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (auth.hash_password(pw), uid))
    conn.execute("DELETE FROM sessions WHERE user_id = ?", (uid,))
    conn.commit()
    return _admin_render(request, user, conn, credentials={"username": target["username"], "password": pw, "action": "má nové heslo"})


@app.post("/admin/uzivatele/{uid}/aktivni")
def admin_toggle_active(request: Request, uid: int, user=Depends(admin_user), conn=Depends(get_db)):
    if uid == user["id"]:
        return redirect("/admin", request, err="Vlastní účet deaktivovat nejde.")
    target = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
    if not target:
        raise HTTPException(status_code=404)
    new = 0 if target["active"] else 1
    conn.execute("UPDATE users SET active = ? WHERE id = ?", (new, uid))
    if not new:
        conn.execute("DELETE FROM sessions WHERE user_id = ?", (uid,))
        conn.execute("DELETE FROM push_subscriptions WHERE user_id = ?", (uid,))
    conn.commit()
    return redirect("/admin", request, ok=f"Účet {target['display_name']} {'aktivován' if new else 'deaktivován'}")


@app.post("/admin/uzivatele/{uid}/jmeno")
def admin_rename(request: Request, uid: int, display_name: str = Form(""), user=Depends(admin_user), conn=Depends(get_db)):
    name = display_name.strip()[:40]
    if not name:
        return redirect("/admin", request, err="Jméno nesmí být prázdné.")
    conn.execute("UPDATE users SET display_name = ? WHERE id = ?", (name, uid))
    conn.commit()
    return redirect("/admin", request, ok="Jméno uloženo")


@app.post("/admin/vyzva")
def admin_challenge(
    request: Request,
    name: str = Form(""),
    start: str = Form(""),
    goal: str = Form(""),
    user=Depends(admin_user),
    conn=Depends(get_db),
):
    try:
        start_d = date.fromisoformat(start)
        goal_i = int(goal)
    except ValueError:
        return redirect("/admin", request, err="Neplatné datum nebo cíl.")
    if not 1 <= goal_i <= MAX_ENTRY:
        return redirect("/admin", request, err=f"Cíl musí být 1–{MAX_ENTRY}.")
    if not date(2020, 1, 1) <= start_d <= date(2100, 1, 1):
        return redirect("/admin", request, err="Neplatné datum začátku.")
    ctx = stats.get_ctx(conn)
    db.set_setting(conn, "challenge_name", name.strip()[:60] or "Kliková výzva")
    db.set_setting(conn, "challenge_start", start_d.isoformat())
    if goal_i != ctx.goal:
        db.set_goal(conn, goal_i, ctx.today.isoformat())  # applies from today; past days stay unchanged
    conn.commit()
    return redirect("/admin", request, ok="Nastavení výzvy uloženo")
