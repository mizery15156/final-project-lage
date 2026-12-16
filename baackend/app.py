"""PlayCourt: Local Sports Venue & Liga Booking (Flask + SQLite).

Run:  pip install flask   ->   python app.py [--demo]   ->   http://127.0.0.1:5000
Admin login is created on first run (see console). Set PLAYCOURT_ADMIN_PASSWORD to choose it.
Env: MYSQL_HOST, MYSQL_PORT, MYSQL_USER, MYSQL_PASSWORD, MYSQL_DATABASE, MYSQL_SSL, PLAYCOURT_FEE_PCT (3-5, default 4), SECRET_KEY, PLAYCOURT_TZ_HOURS (default 8 = Philippines),
     PLAYCOURT_HTTPS=1 (secure cookies), HOST, PORT.
Email (sign-up confirmation link + password reset link): MAIL_FROM, BREVO_API_KEY (or SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASS),
     PLAYCOURT_BASE_URL = your public address, e.g. https://playcourt.onrender.com (links in emails are built from it, never from the Host header).
"""
import base64, hashlib, json, os, re, secrets, smtplib, ssl, sys, urllib.request
from email.message import EmailMessage
from urllib.parse import urlsplit
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from functools import wraps
from flask import Flask, g, request, session, redirect, url_for, flash, render_template, abort, Response, has_request_context
from markupsafe import Markup, escape
from werkzeug.security import generate_password_hash, check_password_hash

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FRONTEND = os.path.join(ROOT, "frontend")
sys.path.insert(0, ROOT)
import database
def _pct():
    try: p = float(os.environ.get("PLAYCOURT_FEE_PCT", "4"))
    except ValueError: p = 4.0
    return 4.0 if p != p else min(5.0, max(3.0, p))
FEE_PCT = _pct()  # platform fee, 3-5%
TZ = timezone(timedelta(hours=float(os.environ.get("PLAYCOURT_TZ_HOURS", "8"))))  # server clock may be UTC; venues are in PH time
MAX_HOLDS = 3      # unpaid reservations one captain may hold at once (stops slot hoarding)
DEPOSIT_PCT = 50   # non-refundable deposit = 50% of the slot rate
HOLD_MIN = 10      # minutes a pending slot stays locked
SPORTS = ["Basketball", "Badminton", "Futsal", "Pickleball"]
TS = "%Y-%m-%d %H:%M:%S"
ICON = {"Basketball": "\U0001F3C0", "Badminton": "\U0001F3F8", "Futsal": "\u26BD", "Pickleball": "\U0001F3D3"}

# Barangay centers for the "no GPS" fallback. Add more: copy each barangay's lat/lng from Google Maps.
BARANGAYS = {"Tagum City center": (7.4478, 125.8078)}



# ---------------------------------------------------------------- helpers
def local_now(): return datetime.now(TZ).replace(tzinfo=None)
def today(): return local_now().date()
def now(): return local_now().strftime(TS)
def peso(c): return "\u20b1{:,.2f}".format((c or 0) / 100)
def hl(h):
    h = h % 24 if h != 24 else 0
    return "%d:00 %s" % (h % 12 or 12, "AM" if h < 12 else "PM")
def hlabel(h):
    """Dropdown text: 0 = 12:00 AM (midnight), 12 = 12:00 PM (noon), 24 = 12:00 AM at the end of the day."""
    return hl(h) + (" (midnight)" if h == 0 else " (noon)" if h == 12 else " (midnight, end of day)" if h == 24 else "")
HOURS_OPEN = [(h, hlabel(h)) for h in range(0, 24)]     # opening time choices: 12:00 AM ... 11:00 PM
HOURS_CLOSE = [(h, hlabel(h)) for h in range(1, 25)]    # closing time choices: 1:00 AM ... 12:00 AM (end of day)
def hrs(o, c): return "Open 24 hours" if (o, c) == (0, 24) else "Open %s to %s" % (hl(o), hl(c))
def toint(x):
    try: v = int(str(x).strip())
    except (TypeError, ValueError): return None
    return v if abs(v) < 2**31 else None   # keeps absurd ids away from SQLite (OverflowError -> 500)
def cents(x):
    x = str(x).strip().replace(",", "")
    if len(x) > 20: return None
    try: d = Decimal(x)
    except InvalidOperation: return None
    if not d.is_finite(): return None
    c = int((d * 100).to_integral_value())
    return c if 100 <= c <= 10_000_000 else None   # P1 - P100,000
def past(day, hour): return datetime.strptime(day, "%Y-%m-%d") + timedelta(hours=hour) <= local_now()
def split_fee(dep):
    fee = int((Decimal(dep) * Decimal(str(FEE_PCT)) / 100).quantize(Decimal(1), rounding=ROUND_HALF_UP)); return fee, dep - fee
RATING_SQL = "(SELECT ROUND(AVG(stars), 1) FROM reviews r WHERE r.venue_id=v.id) rating, (SELECT COUNT(*) FROM reviews r WHERE r.venue_id=v.id) nrev"

# ---- account recovery helpers
RESET_MIN = 60                                   # password reset links (emailed or made by the admin) work for 60 minutes, once
CODE_ABC = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"    # no 0/O or 1/I, easy to copy by hand
def new_code():
    s = "".join(secrets.choice(CODE_ABC) for _ in range(12)); return "-".join((s[:4], s[4:8], s[8:]))
def norm_code(x): return re.sub(r"[^A-Z0-9]", "", str(x or "").upper())[:24]
def tok_hash(t): return hashlib.sha256(str(t).encode()).hexdigest()   # reset tokens are stored hashed
def initials(name):
    parts = [p for p in str(name or "").split() if p]
    return ((parts[0][0] + (parts[-1][0] if len(parts) > 1 else "")) if parts else "?").upper()
UCOLS = "id,name,email,pw,role,active,phone,recovery,ver,bio,photo_v,verified"   # every user column except the photo bytes
def km(a_lat, a_lng, b_lat, b_lng):
    """Great-circle distance in kilometres (haversine)."""
    from math import radians, sin, cos, asin, sqrt
    p1, p2 = radians(a_lat), radians(b_lat); dp, dl = p2 - p1, radians(b_lng - a_lng)
    return 6371 * 2 * asin(sqrt(sin(dp / 2) ** 2 + cos(p1) * cos(p2) * sin(dl / 2) ** 2))
def tofloat(x, lo, hi):
    try: v = float(str(x).strip())
    except (TypeError, ValueError): return None
    return v if lo <= v <= hi else None   # also rejects nan/inf
def parse_coords(text):
    """Pull (lat, lng) from a pasted Google Maps link or a plain '7.4478, 125.8078'."""
    t = str(text or "")[:300]
    for pat in (r"@(-?\d{1,2}\.\d+),(-?\d{1,3}\.\d+)",
                r"!3d(-?\d{1,2}\.\d+)!4d(-?\d{1,3}\.\d+)",
                r"[?&](?:q|ll|query)=(-?\d{1,2}\.\d+)(?:,|%2C)(-?\d{1,3}\.\d+)",
                r"^\s*(-?\d{1,2}\.\d+)\s*[, ]\s*(-?\d{1,3}\.\d+)\s*$"):
        m = re.search(pat, t)
        if m:
            lat, lng = tofloat(m[1], -90, 90), tofloat(m[2], -180, 180)
            if lat is not None and lng is not None:
                return lat, lng
    return None
def like(s): return "%" + re.sub(r"([\\%_])", r"\\\1", s) + "%"   # LIKE pattern with wildcards escaped
def pw_err(pw, confirm):
    return ("Password must be 8-100 characters." if not 8 <= len(pw) <= 100 else
            "Passwords do not match." if pw != confirm else None)

app = Flask(__name__, template_folder=os.path.join(FRONTEND, "templates"), static_folder=os.path.join(FRONTEND, "static"))
def asset(name):   # the ?v= number makes browsers reload a changed file
    return url_for("static", filename=name, v=int(os.path.getmtime(os.path.join(app.static_folder, name))))
app.add_template_global(asset)
PHOTO_REL = "uploads/courts"                # court photos are saved in static/uploads/courts/
MAX_PHOTOS = 6                              # per court
def photo_path(name): return os.path.join(app.static_folder, PHOTO_REL, name)
def restore_photo(p):
    path = photo_path(p["file"])
    if os.path.isfile(path): return True
    row = one("SELECT data FROM court_photos WHERE id=?", p["id"])
    if not row or not row["data"]: return False
    os.makedirs(photo_path(""), exist_ok=True)
    with open(path, "wb") as f: f.write(row["data"])
    return True
def court_photos(venue_id):
    """{court_id: [photo rows]} for one venue. Rows whose file is missing from static/ are skipped."""
    out = {}
    for p in q("SELECT p.id, p.court_id, p.file FROM court_photos p JOIN courts c ON c.id=p.court_id WHERE c.venue_id=? ORDER BY p.id", venue_id):
        if restore_photo(p): out.setdefault(p["court_id"], []).append(p)
    return out
def csp(nonce):
    """Only our own files may load."""
    return ("default-src 'none'; style-src 'self' 'unsafe-inline'; script-src 'self' 'nonce-%s'; "
            "img-src 'self'; form-action 'self'; base-uri 'none'" % nonce)
def _secret():
    if os.environ.get("SECRET_KEY"): return os.environ["SECRET_KEY"]
    p = os.path.join(HERE, ".secret")
    try:
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)   # owner-only, race-safe
        with os.fdopen(fd, "w") as f: f.write(secrets.token_hex(32))
    except FileExistsError: pass
    with open(p) as f: return f.read().strip()
app.config.update(SECRET_KEY=_secret(), SESSION_COOKIE_SAMESITE="Lax", SESSION_COOKIE_HTTPONLY=True,
                  SESSION_COOKIE_SECURE=os.environ.get("PLAYCOURT_HTTPS") == "1",
                  PERMANENT_SESSION_LIFETIME=timedelta(days=7), MAX_CONTENT_LENGTH=64 * 1024,
                  SEND_FILE_MAX_AGE_DEFAULT=timedelta(days=30))

def db():
    if "db" not in g:
        g.db = database.Connection()
    return g.db
def q(sql, *a): return db().execute(sql, a).fetchall()
def one(sql, *a): return db().execute(sql, a).fetchone()
def ex(sql, *a): return db().execute(sql, a)
@contextmanager
def tx():
    d = db(); d.begin()
    try: yield d
    except BaseException: d.end(False); raise
    else: d.end(True)
@app.teardown_appcontext
def _close(_):
    d = g.pop("db", None)
    if d: d.close()

SECRET_FIELD = re.compile(r"^t$|pw|pass|confirm|current|code|token|recovery", re.I)
@app.after_request
def log_input(resp):
    """Save what people typed or uploaded in activity_log. Passwords, codes and tokens are hidden."""
    if request.endpoint == "static" or not (request.method == "POST" or request.args): return resp
    try:
        data = {}
        for src in (request.args, request.form):
            for k, v in src.items(multi=True):
                data[k[:60]] = "***" if SECRET_FIELD.search(k) else "(image)" if k == "photo" else v[:500]
        for k, f in request.files.items(): data[k[:60]] = "file: " + (f.filename or "")[:200]
        path = re.sub(r"(/(?:reset|verify|confirm)[^/]*/)[^/]+", r"\1***", request.path)
        ex("INSERT INTO activity_log(user_id,method,path,data,status,created) VALUES(?,?,?,?,?,?)",
           session.get("uid"), request.method, path[:300], json.dumps(data, ensure_ascii=False)[:20000], resp.status_code, now())
    except Exception as e:   # logging must never break the page
        print("[PlayCourt] activity log skipped:", type(e).__name__, flush=True)
    return resp

def release(b, status):
    """Release a pending hold (slot -> open, booking -> failed/expired)."""
    with tx() as d:
        if d.execute("UPDATE bookings SET status=? WHERE id=? AND status='pending'", (status, b["id"])).rowcount and b["slot_id"]:
            d.execute("UPDATE slots SET status='open' WHERE id=? AND status='pending'", (b["slot_id"],))
def expire():
    cut = (local_now() - timedelta(minutes=HOLD_MIN)).strftime(TS)
    for b in q("SELECT id,slot_id FROM bookings WHERE status='pending' AND created<?", cut): release(b, "expired")

def ensure_slots(v, day):
    n = one("SELECT (SELECT COUNT(*) FROM courts WHERE venue_id=?) * ? ", v["id"], v["close_h"] - v["open_h"])[0]
    have = one("SELECT COUNT(*) FROM slots s JOIN courts c ON c.id=s.court_id WHERE c.venue_id=? AND s.day=? AND s.hour>=? AND s.hour<?",
               v["id"], day, v["open_h"], v["close_h"])[0]
    if have >= n: return      # GET requests only take the write lock when slots are actually missing
    with tx() as d:
        for c in d.execute("SELECT id FROM courts WHERE venue_id=?", (v["id"],)).fetchall():
            for h in range(v["open_h"], v["close_h"]):
                d.execute("INSERT OR IGNORE INTO slots(court_id,day,hour) VALUES(?,?,?)", (c["id"], day, h))

def note(d, uid, msg): d.execute("INSERT INTO notes(user_id,msg,created) VALUES(?,?,?)", (uid, msg, now()))

def settle(b, ok):
    """Flowchart Fig. 3: payment success -> save + calendar BOOKED + confirmations; failure -> slot OPEN."""
    with tx() as d:
        if d.execute("UPDATE bookings SET status=?, paid_at=? WHERE id=? AND status='pending'",
                     ("paid" if ok else "failed", now() if ok else None, b["id"])).rowcount != 1:
            return False
        if b["slot_id"]: d.execute("UPDATE slots SET status=? WHERE id=?", ("booked" if ok else "open", b["slot_id"]))
        if ok:
            cap = d.execute("SELECT name FROM users WHERE id=?", (b["user_id"],)).fetchone()["name"]
            note(d, b["user_id"], "Confirmed %s: %s. Deposit %s paid (non-refundable)." % (b["ref"], b["label"], peso(b["deposit"])))
            note(d, b["owner_id"], "New booking %s from %s: %s. You will receive %s." % (b["ref"], cap, b["label"], peso(b["deposit"] - b["fee"])))
    return True

# ---------------------------------------------------------------- auth plumbing
FAILS = {}
DUMMY_HASH = generate_password_hash("not-a-real-password")   # equalises timing so unknown emails cannot be probed
def prune_fails():
    if len(FAILS) > 2000:   # the lockout table must not grow forever
        cut = datetime.now() - timedelta(minutes=5)
        for k in [k for k, v in FAILS.items() if not v or v[-1] < cut]: FAILS.pop(k, None)
def safe_next(n):
    ok = n.startswith("/") and not n.startswith("//") and not any(c in n for c in "\\\r\n")   # "/\\evil.com" is an open redirect in browsers
    return n if ok else url_for("dash")
@app.before_request
def _pre():
    if request.endpoint == "static": g.user = None; return   # static downloads need no session or database
    if request.endpoint == "add_photo": request.max_content_length = 400 * 1024   # must be set before request.form is read
    session.setdefault("t", secrets.token_hex(16))
    g.user = None
    g.nonce = secrets.token_urlsafe(16)   # per-request nonce so only our inline script may run
    if session.get("uid"):
        u = one("SELECT " + UCOLS + " FROM users WHERE id=? AND active=1", session["uid"])
        if u and u["ver"] == session.get("ver", 0): g.user = u   # a password change logs out every other device
        else: session.pop("uid", None); session.pop("ver", None)
    if request.method == "POST" and not secrets.compare_digest(request.form.get("t", "").encode(), session["t"].encode()): abort(400)
    expire()
@app.after_request
def _sec(r):
    r.headers.update({"X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "same-origin",
                      "Content-Security-Policy": csp(g.get("nonce", ""))})
    if request.endpoint == "avatar": return r   # photos carry their own cache header
    if g.get("user") or request.endpoint in ("forgot", "reset", "recovery_code", "verify_link", "check_email", "resend"):
        r.headers["Cache-Control"] = "no-store"   # never cache logged-in or recovery pages
    return r
@app.context_processor
def _ctx():
    return dict(user=g.get("user"), nonce=g.get("nonce", ""), csrf=lambda: Markup('<input type="hidden" name="t" value="%s">' % session.get("t", "")),
                peso=peso, hl=hl, hrs=hrs, HOURS_OPEN=HOURS_OPEN, HOURS_CLOSE=HOURS_CLOSE, initials=initials, av=avatar_tag, SPORTS=SPORTS, ICON=ICON, BARANGAYS=BARANGAYS, DEPOSIT=DEPOSIT_PCT, HOLD=HOLD_MIN, FEE="%g" % FEE_PCT, today=today().isoformat())
app.add_template_filter(peso, "peso")

def need(*roles):
    def deco(f):
        @wraps(f)
        def w(*a, **k):
            if not g.user:
                flash("Please log in first.", "err"); return redirect(url_for("login", next=request.path))
            if roles and g.user["role"] not in roles: abort(403)
            return f(*a, **k)
        return w
    return deco
ERR = {400: "The form expired. Go back, refresh and try again.", 403: "You do not have access to this page.", 404: "We could not find that page.",
       405: "That action is not allowed here.", 413: "That request was too large.", 500: "Something went wrong on our side. Please try again.",
       503: "The database is busy. Please try again in a moment."}
def _err(e):
    code = getattr(e, "code", None) or 500
    return render_template("err.html", code=code, name=getattr(e, "name", "Error"), msg=ERR.get(code, "Something went wrong.")), code
for _c in (400, 403, 404, 405, 413, 500): app.register_error_handler(_c, _err)
@app.errorhandler(database.OperationalError)
def _busy(e): return render_template("err.html", code=503, name="Busy", msg=ERR[503]), 503

# ---------------------------------------------------------------- email: confirmation + password reset links
MAIL_FROM = os.environ.get("PLAYCOURT_MAIL_FROM") or os.environ.get("MAIL_FROM") or os.environ.get("SMTP_FROM") or ""   # a sender you verified in Brevo, e.g. noreply@yourdomain.ph
BREVO_KEY = os.environ.get("BREVO_API_KEY", "")     # Brevo v3 API key. Uses HTTPS, so it works where SMTP ports are blocked (Render free plan)
SMTP_HOST = os.environ.get("SMTP_HOST", "")         # or any SMTP server instead of Brevo's API
try: SMTP_PORT = int(os.environ.get("SMTP_PORT", "587"))
except ValueError: SMTP_PORT = 587
SMTP_USER, SMTP_PASS = os.environ.get("SMTP_USER", ""), os.environ.get("SMTP_PASS", "")
BASE_URL = (os.environ.get("PLAYCOURT_BASE_URL") or os.environ.get("RENDER_EXTERNAL_URL") or "").strip().rstrip("/")   # public address; emailed links are built from this (Render sets RENDER_EXTERNAL_URL by itself)
VERIFY_HOURS = 24    # a confirmation link works for 24 hours
RESEND_SEC = 60      # one email per account per minute at most (stops mail-bombing)

def site_url(path):
    """Absolute link for an email. Built from PLAYCOURT_BASE_URL, never from the Host header (a forged Host would poison reset links).
    Without it, only localhost is trusted (local testing). Returns None when no safe address is known."""
    if BASE_URL: return BASE_URL + path
    if has_request_context() and urlsplit(request.host_url).hostname in ("localhost", "127.0.0.1", "::1"):
        return request.host_url.rstrip("/") + path
    return None
def mail_ready():
    """True when emails can really be sent. When False, sign-up skips email confirmation (local testing) and the admin sees a warning."""
    return bool(MAIL_FROM and (BREVO_KEY or SMTP_HOST) and site_url("/"))

def send_mail(to, subject, text, html=None):
    """Send one email via Brevo's HTTPS API (BREVO_API_KEY) or plain SMTP (SMTP_HOST). True if the service accepted it. Never raises."""
    if BREVO_KEY:
        m = re.search(r"<([^>]+)>", MAIL_FROM); sender = (m.group(1) if m else MAIL_FROM).strip()
        body = {"sender": {"name": "PlayCourt", "email": sender}, "to": [{"email": to}], "subject": subject, "textContent": text}
        if html: body["htmlContent"] = html
        req = urllib.request.Request("https://api.brevo.com/v3/smtp/email", data=json.dumps(body).encode(), method="POST",
                                     headers={"api-key": BREVO_KEY, "content-type": "application/json", "accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=12) as r: return 200 <= r.status < 300
        except Exception as e:   # HTTPError carries Brevo's reason (unverified sender, blocked IP, inactive account...): print it so it can be fixed
            why = e.read()[:300].decode("utf-8", "replace") if hasattr(e, "read") else ""
            print("[PlayCourt] Brevo did not send the email:", e, why, flush=True); return False
    if SMTP_HOST:
        msg = EmailMessage(); msg["Subject"] = subject; msg["From"] = MAIL_FROM; msg["To"] = to
        msg.set_content(text)
        if html: msg.add_alternative(html, subtype="html")
        try:
            with (smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=12, context=ssl.create_default_context()) if SMTP_PORT == 465
                  else smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=12)) as srv:
                if SMTP_PORT != 465: srv.starttls(context=ssl.create_default_context())
                if SMTP_USER: srv.login(SMTP_USER, SMTP_PASS)
                srv.send_message(msg)
            return True
        except Exception as e:
            print("[PlayCourt] SMTP did not send the email:", e, flush=True); return False
    print("[PlayCourt] Email is not set up: set MAIL_FROM and BREVO_API_KEY (or SMTP_HOST).", flush=True); return False

def issue_token(d, uid, kind, minutes):
    """New one-time link token for a user (call inside tx()). Only its hash is stored. Older links of that kind stop working."""
    t = secrets.token_urlsafe(32)
    d.execute("DELETE FROM email_tokens WHERE expires<? OR (user_id=? AND kind=?)", (now(), uid, kind))
    d.execute("INSERT INTO email_tokens(user_id,kind,token,created,expires) VALUES(?,?,?,?,?)",
              (uid, kind, tok_hash(t), now(), (local_now() + timedelta(minutes=minutes)).strftime(TS)))
    return t
def recently_mailed(uid):
    c = one("SELECT MAX(created) c FROM email_tokens WHERE user_id=?", uid)["c"]
    return bool(c and (local_now() - datetime.strptime(c, TS)).total_seconds() < RESEND_SEC)

LINKS = {"verify": ("Confirm your PlayCourt email", "Welcome to PlayCourt! Press the button to confirm your email address and activate your account.",
                    "Confirm my email", "/verify/", VERIFY_HOURS * 60, "%d hours" % VERIFY_HOURS, "If you did not sign up for PlayCourt, you can ignore this email."),
         "reset": ("Reset your PlayCourt password", "We got a request to reset your PlayCourt password. Press the button to choose a new one.",
                   "Choose a new password", "/reset/", RESET_MIN, "%d minutes" % RESET_MIN, "If you did not ask for this, ignore this email. Your password stays the same.")}
def send_link(u, kind):
    """Email the user a one-time 'verify' or 'reset' link. u needs id, name, email. Returns True if the mail service accepted it."""
    subject, intro, button, path, minutes, life, ignore = LINKS[kind]
    with tx() as d: t = issue_token(d, u["id"], kind, minutes)
    link = site_url(path + t) or ""; first = (u["name"].split() or ["there"])[0]
    text = "Hi %s,\n\n%s\n\n%s\n\nThis link works for %s. %s\n\n- PlayCourt" % (first, intro, link, life, ignore)
    html = ('<div style="font-family:Arial,sans-serif;max-width:480px;margin:auto;padding:24px;color:#111"><h2 style="margin:0 0 12px">PlayCourt</h2>'
            '<p>Hi %s,</p><p>%s</p><p style="margin:24px 0"><a href="%s" style="background:#c6ff3d;color:#0a1200;font-weight:bold;padding:12px 22px;'
            'border-radius:10px;text-decoration:none;display:inline-block">%s</a></p>'
            '<p style="font-size:13px;color:#555">Button not working? Copy this link into your browser:<br>%s</p>'
            '<p style="font-size:13px;color:#555">This link works for %s. %s</p></div>') % (escape(first), intro, link, button, link, life, ignore)
    ok = bool(send_mail(u["email"], subject, text, html))
    if not ok: ex("DELETE FROM email_tokens WHERE user_id=? AND kind=?", u["id"], kind)   # so the person can try again right away
    return ok

# ---------------------------------------------------------------- public + auth
@app.get("/")
def home():
    sport = request.args.get("sport"); sport = sport if sport in SPORTS else None
    find = request.args.get("q", "").strip()[:60]; mx = toint(request.args.get("max")); where, a = [], []
    if sport: where.append("c.sport=?"); a.append(sport)
    if find: where.append("(v.name LIKE ? OR v.address LIKE ?)"); a += ["%" + find + "%"] * 2   # name or barangay
    vs = q("SELECT v.*, group_concat(DISTINCT c.sport) sports, MIN(c.rate) low, " + RATING_SQL + " FROM venues v JOIN courts c ON c.venue_id=v.id "
           + ("WHERE " + " AND ".join(where) + " " if where else "") + "GROUP BY v.id "
           + ("HAVING MIN(c.rate)<=? " if mx and mx > 0 else "") + "ORDER BY v.name", *(a + ([mx * 100] if mx and mx > 0 else [])))
    lat, lng = tofloat(request.args.get("lat"), -90, 90), tofloat(request.args.get("lng"), -180, 180)
    vs = [dict(v) for v in vs]
    if lat is not None and lng is not None:
        for v in vs:
            v["km"] = km(lat, lng, v["lat"], v["lng"]) if v["lat"] is not None else None
        vs.sort(key=lambda v: (v["km"] is None, v["km"] or 0))
    stats = one("SELECT (SELECT COUNT(*) FROM venues) venues, (SELECT COUNT(*) FROM courts) courts, (SELECT COUNT(*) FROM ligas WHERE starts>=?) ligas", today().isoformat())
    return render_template("home.html", venues=vs, sport=sport, stats=stats, find=find, mx=mx if mx and mx > 0 else None)

@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        f = request.form; name = f.get("name", "").strip(); email = f.get("email", "").strip().lower()
        pw = f.get("password", ""); confirm = f.get("confirm", ""); role = f.get("role")
        err = ("Enter your full name (2-60 characters)." if not 2 <= len(name) <= 60 else
               "Enter a valid email address." if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email) or len(email) > 120 else
               pw_err(pw, confirm) or
               ("Choose Team Captain or Venue Owner." if role not in ("captain", "owner") else None))
        if not err and (BREVO_KEY or SMTP_HOST) and not mail_ready():   # email is switched on but incomplete: never skip confirmation
            err = "Sign-up emails are not set up correctly on this server yet (MAIL_FROM or the site address is missing). Please tell the site admin."
            print("[PlayCourt] Sign-up blocked: set MAIL_FROM and PLAYCOURT_BASE_URL.", flush=True)
        if not err:
            ready = mail_ready(); pw_hash = generate_password_hash(pw); uid = None
            with tx() as d:
                u = d.execute("SELECT id, verified FROM users WHERE email=?", (email,)).fetchone()
                if u and u["verified"]: err = "That email is already registered."
                elif u and ready and recently_mailed(u["id"]):
                    err = "We just emailed a confirmation link to that address. Please wait a minute, then try again."
                elif u:   # an unconfirmed leftover (abandoned, or someone else typed this address): the new sign-up takes it over, the old link dies
                    d.execute("UPDATE users SET name=?, pw=?, role=?, verified=? WHERE id=?", (name, pw_hash, role, 0 if ready else 1, u["id"])); uid = u["id"]
                else:
                    uid = d.execute("INSERT INTO users(name,email,pw,role,verified) VALUES(?,?,?,?,?)", (name, email, pw_hash, role, 0 if ready else 1)).lastrowid
            if uid:
                if not ready:   # no email service on this server (local testing): skip confirmation so the app still works
                    flash("Account created. Email is not set up on this server, so confirmation was skipped (local testing). You can log in now.", "ok")
                    return redirect(url_for("login"))
                session["vemail"] = email; session.pop("vfail", None)
                if not send_link({"id": uid, "name": name, "email": email}, "verify"):
                    session["vfail"] = 1
                    flash("The confirmation email could not be sent. Check the address, then press Send a new link.", "err")
                return redirect(url_for("check_email"))
        flash(err, "err")
    return render_template("register.html")

@app.get("/check-email")
def check_email():
    """Shown after sign-up: tells the person to open the link we emailed."""
    email = session.get("vemail")
    if not email: return redirect(url_for("register"))
    return render_template("check.html", email=email, hours=VERIFY_HOURS, failed=bool(session.pop("vfail", None)))

@app.route("/resend", methods=["GET", "POST"])
def resend():
    """Send a new confirmation link. The answer is the same for every address, so nobody can probe which emails have accounts."""
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email) or len(email) > 120:
            flash("Enter a valid email address.", "err"); return render_template("resend.html")
        u = one("SELECT id, name, email, verified, active FROM users WHERE email=?", email)
        if u and not u["verified"] and u["active"] and mail_ready() and not recently_mailed(u["id"]) and not send_link(u, "verify"):
            session["vfail"] = 1
        session["vemail"] = email
        return redirect(url_for("check_email"))
    return render_template("resend.html")

@app.get("/verify/<token>")
def verify_link(token):
    """The link in the confirmation email. Opening it twice is harmless."""
    r = one("SELECT user_id, expires FROM email_tokens WHERE kind='verify' AND token=?", tok_hash(token[:100]))
    if not r or r["expires"] < now(): return render_template("verify_bad.html"), 400
    ex("UPDATE users SET verified=1 WHERE id=?", r["user_id"])
    flash("Email confirmed! You can log in now.", "ok")
    return redirect(url_for("login"))

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower(); key = (email, request.remote_addr)
        prune_fails()
        tries = [t for t in FAILS.get(key, []) if t > datetime.now() - timedelta(minutes=5)]
        u = one("SELECT * FROM users WHERE email=?", email)
        good = check_password_hash(u["pw"] if u else DUMMY_HASH, request.form.get("password", "")) and bool(u and u["active"])
        if len(tries) >= 5: flash("Too many attempts. Try again in 5 minutes.", "err")
        elif good and not u["verified"]:
            flash("Please confirm your email before logging in. Open the link we emailed you, or ask for a new one below.", "err")
        elif good:
            FAILS.pop(key, None); keep = session["t"]; session.clear(); session["t"] = keep
            session["uid"] = u["id"]; session["ver"] = u["ver"]; session.permanent = True
            return redirect(safe_next(request.args.get("next", "")))
        else:
            FAILS[key] = tries + [datetime.now()]
            flash("Account not found, wrong password, or account disabled.", "err")
    return render_template("login.html")

@app.post("/logout")
def logout(): session.clear(); return redirect(url_for("home"))

# ---------------------------------------------------------------- forgot password + profile
def finish_reset(d, uid, pw, how):
    """Set a new password, issue a new recovery code, kill old sessions and reset links. Runs inside tx()."""
    code = new_code()
    d.execute("UPDATE users SET pw=?, recovery=?, ver=ver+1 WHERE id=?", (generate_password_hash(pw), generate_password_hash(norm_code(code)), uid))
    d.execute("DELETE FROM email_tokens WHERE user_id=? AND kind='reset'", (uid,))
    note(d, uid, "Your password was reset %s. You were logged out on other devices and given a new recovery code." % how)
    return code

@app.get("/recovery-code")
def recovery_code():
    """Shows a freshly issued recovery code exactly once."""
    code = session.pop("newcode", None)
    if not code: return redirect(url_for("profile") if g.user else url_for("login"))
    return render_template("recovery.html", code=code)

@app.route("/forgot", methods=["GET", "POST"])
def forgot():
    if g.user: return redirect(url_for("profile"))
    if request.method == "POST":
        f = request.form; email = f.get("email", "").strip().lower()
        if f.get("mode") == "link":   # "email me a link": same answer for every address, so nobody can probe who has an account
            u = one("SELECT id, name, email, verified, active FROM users WHERE email=?", email) if email else None
            if u and u["active"] and mail_ready() and not recently_mailed(u["id"]):
                send_link(u, "reset" if u["verified"] else "verify")   # an unconfirmed account gets a confirmation link instead
            flash("If that email has a PlayCourt account, we sent a link to it. Check your inbox and spam folder.", "ok")
            return render_template("forgot.html")
        pw = f.get("password", "")
        key = ("recover", email, request.remote_addr); prune_fails()
        tries = [t for t in FAILS.get(key, []) if t > datetime.now() - timedelta(minutes=5)]
        err = pw_err(pw, f.get("confirm", ""))
        if len(tries) >= 5: flash("Too many attempts. Try again in 5 minutes.", "err")
        elif err: flash(err, "err")
        else:
            u = one("SELECT * FROM users WHERE email=?", email)
            good = check_password_hash(u["recovery"] if u and u["recovery"] else DUMMY_HASH, norm_code(f.get("code"))) \
                and bool(u and u["active"] and u["recovery"])
            if good:
                FAILS.pop(key, None)
                with tx() as d: session["newcode"] = finish_reset(d, u["id"], pw, "with your recovery code")
                flash("Password changed! Your old recovery code no longer works. Save this new one, then log in.", "ok")
                return redirect(url_for("recovery_code"))
            FAILS[key] = tries + [datetime.now()]
            flash("That email and recovery code do not match. Lost your code? Use the email link above, or ask the PlayCourt admin for a reset link.", "err")
    return render_template("forgot.html")

@app.route("/reset/<token>", methods=["GET", "POST"])
def reset(token):
    """One-time link: emailed to the person, or made by the admin for someone who cannot get email."""
    r = one("SELECT t.id, t.user_id, u.name, u.email FROM email_tokens t JOIN users u ON u.id=t.user_id "
            "WHERE t.kind='reset' AND t.token=? AND t.expires>? AND u.active=1", tok_hash(token[:100]), now())
    if r and request.method == "POST":
        pw = request.form.get("password", ""); err = pw_err(pw, request.form.get("confirm", ""))
        if err: flash(err, "err")
        else:
            with tx() as d:
                if d.execute("DELETE FROM email_tokens WHERE id=?", (r["id"],)).rowcount != 1: abort(400)
                session["newcode"] = finish_reset(d, r["user_id"], pw, "with a reset link")
            session.pop("uid", None)
            flash("Password changed! Save your new recovery code, then log in.", "ok")
            return redirect(url_for("recovery_code"))
    return render_template("reset.html", r=r)

@app.route("/profile", methods=["GET", "POST"])
@need()
def profile():
    u = g.user
    if request.method == "POST":
        f = request.form; do = f.get("do"); cur_ok = check_password_hash(u["pw"], f.get("current", "")); err = None
        if do == "details":
            name = f.get("name", "").strip(); email = f.get("email", "").strip().lower(); phone = f.get("phone", "").strip()
            bio = re.sub(r"\r\n?", "\n", f.get("bio", "")).strip(); bio = re.sub(r"\n{3,}", "\n\n", bio)
            err = ("Enter your full name (2-60 characters)." if not 2 <= len(name) <= 60 else
                   "Keep your description under 300 characters." if len(bio) > 300 else
                   "Enter a valid email address." if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email) or len(email) > 120 else
                   "Enter a valid mobile number, e.g. 0917 123 4567." if phone and not re.fullmatch(r"\+?[0-9][0-9 ()-]{6,19}", phone) else
                   "Enter your current password to change your email." if email != u["email"] and not cur_ok else None)
            if not err:
                try:
                    ex("UPDATE users SET name=?, email=?, phone=?, bio=? WHERE id=?", name, email, phone or None, bio or None, u["id"])
                    flash("Profile saved.", "ok")
                except database.IntegrityError: err = "That email is already used by another account."
        elif do == "password":
            pw = f.get("password", "")
            err = "Your current password is wrong." if not cur_ok else pw_err(pw, f.get("confirm", ""))
            if not err:
                with tx() as d:
                    d.execute("UPDATE users SET pw=?, ver=ver+1 WHERE id=?", (generate_password_hash(pw), u["id"]))
                    note(d, u["id"], "Your password was changed. Other devices were logged out.")
                session["ver"] = u["ver"] + 1   # stay logged in here
                flash("Password changed. You were logged out on other devices.", "ok")
        elif do == "photo":
            # the browser shrinks the picture to a 256px JPEG before upload (see base.html), so no image library is needed here
            try: data = base64.b64decode(f.get("photo", ""), validate=True)
            except (ValueError, TypeError): data = b""
            if not (1000 <= len(data) <= 45_000 and data[:3] == b"\xff\xd8\xff" and data.rstrip(b"\0")[-2:] == b"\xff\xd9"):
                err = "That picture could not be used. Choose a JPG or PNG photo and try again."
            else:
                ex("UPDATE users SET photo=?, photo_v=photo_v+1 WHERE id=?", data, u["id"]); flash("Profile picture updated.", "ok")
        elif do == "photo_remove":
            ex("UPDATE users SET photo=NULL, photo_v=0 WHERE id=?", u["id"]); flash("Profile picture removed.", "ok")
        elif do == "recovery":
            if not cur_ok: err = "Your current password is wrong."
            else:
                code = new_code(); ex("UPDATE users SET recovery=? WHERE id=?", generate_password_hash(norm_code(code)), u["id"])
                session["newcode"] = code; flash("New recovery code created. Your old code no longer works.", "ok")
                return redirect(url_for("recovery_code"))
        else: abort(400)
        if err: flash(err, "err")
        return redirect(url_for("profile"))
    if u["role"] == "captain":
        st = one("SELECT COUNT(*) a, COALESCE(SUM(status='paid'),0) b FROM bookings WHERE user_id=?", u["id"]); stats = [("Bookings", st["a"]), ("Confirmed", st["b"])]
    elif u["role"] == "owner":
        stats = [("Venues", one("SELECT COUNT(*) FROM venues WHERE owner_id=?", u["id"])[0]),
                 ("Paid bookings", one("SELECT COUNT(*) FROM bookings WHERE owner_id=? AND status='paid'", u["id"])[0])]
    else: stats = [("Users", one("SELECT COUNT(*) FROM users")[0]), ("Paid bookings", one("SELECT COUNT(*) FROM bookings WHERE status='paid'")[0])]
    return render_template("profile.html", stats=stats)

# ---------------------------------------------------------------- people, search, discoveries
def avatar_tag(u, cls=""):
    """Profile picture if the user uploaded one, otherwise their initials. u needs id, name, photo_v."""
    if u["photo_v"]:
        return Markup('<img class="av %s" src="%s" alt="" loading="lazy">') % (cls, url_for("avatar", id=u["id"], v=u["photo_v"]))
    return Markup('<span class="av %s" aria-hidden="true">%s</span>') % (cls, initials(u["name"]))

def venue_cards(sport=None, owner=None):
    """Venues (with at least one court) as dicts: sports list, lowest rate, location."""
    where, a = [], []
    if sport: where.append("v.id IN (SELECT venue_id FROM courts WHERE sport=?)"); a.append(sport)
    if owner: where.append("v.owner_id=?"); a.append(owner)
    return [dict(r) for r in q("SELECT v.*, group_concat(DISTINCT c.sport) sports, MIN(c.rate) low, " + RATING_SQL + " FROM venues v JOIN courts c ON c.venue_id=v.id "
                                + ("WHERE " + " AND ".join(where) + " " if where else "") + "GROUP BY v.id ORDER BY v.name", *a)]

@app.get("/avatar/<int:id>")
def avatar(id):
    r = one("SELECT photo FROM users WHERE id=? AND photo IS NOT NULL", id) or abort(404)
    resp = Response(bytes(r["photo"]), mimetype="image/jpeg")
    resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"   # the URL changes (?v=) whenever the photo does
    return resp

@app.get("/u/<int:id>")
def person(id):
    """Public profile: picture, description, venues (owners) or liga teams (captains). Email and phone stay private."""
    u = one("SELECT " + UCOLS + " FROM users WHERE id=?", id) or abort(404)
    is_admin = bool(g.user and g.user["role"] == "admin"); is_me = bool(g.user and g.user["id"] == id)
    if (u["role"] == "admin" or not u["active"]) and not (is_admin or is_me): abort(404)
    teams = q("SELECT DISTINCT b.team, l.name lname, l.sport, l.starts FROM bookings b JOIN ligas l ON l.id=b.liga_id "
              "WHERE b.user_id=? AND b.kind='liga' AND b.status='paid' ORDER BY l.starts DESC LIMIT 12", id)
    games = one("SELECT COUNT(*) FROM bookings WHERE user_id=? AND kind='court' AND status='paid'", id)[0]
    return render_template("person.html", p=u, venues=venue_cards(owner=id) if u["role"] == "owner" else [],
                           teams=teams, games=games, is_me=is_me, is_admin=is_admin)

@app.get("/search")
def search():
    s = request.args.get("q", "").strip()[:60]; res = None
    if len(s) >= 2:
        p = like(s); adm = bool(g.user and g.user["role"] == "admin"); E = ""
        def people(role):
            return q("SELECT u.id, u.name, u.role, u.bio, u.photo_v, (SELECT COUNT(*) FROM venues WHERE owner_id=u.id) nv FROM users u "
                     "WHERE u.role=? AND u.active=1 AND (u.name LIKE ?" + E + (" OR u.email LIKE ?" + E if adm else "") + ") ORDER BY u.name LIMIT 20",
                     *([role, p] + ([p] if adm else [])))
        res = {
            "venues": q("SELECT v.*, group_concat(DISTINCT c.sport) sports, MIN(c.rate) low, " + RATING_SQL + " FROM venues v LEFT JOIN courts c ON c.venue_id=v.id "
                        "WHERE v.name LIKE ?" + E + " OR v.address LIKE ?" + E + " OR v.id IN (SELECT venue_id FROM courts WHERE sport LIKE ?" + E + ") "
                        "GROUP BY v.id ORDER BY v.name LIMIT 20", p, p, p),
            "courts": q("SELECT c.*, v.name vname, v.address FROM courts c JOIN venues v ON v.id=c.venue_id "
                        "WHERE c.name LIKE ?" + E + " OR c.sport LIKE ?" + E + " ORDER BY c.sport, v.name, c.name LIMIT 30", p, p),
            "owners": people("owner"), "players": people("captain"),
            "ligas": q("SELECT l.*, v.name vname FROM ligas l JOIN venues v ON v.id=l.venue_id WHERE (l.name LIKE ?" + E + " OR l.sport LIKE ?" + E + ") "
                       "AND l.starts>=? ORDER BY l.starts LIMIT 20", p, p, today().isoformat())}
    return render_template("search.html", s=s, res=res, total=sum(len(v) for v in res.values()) if res else 0)

@app.get("/discover")
def discover():
    """Discoveries: venues near you (browser location), popular this month, recently viewed, newly added."""
    a = request.args; sport = a.get("sport"); sport = sport if sport in SPORTS else None
    lat, lng = tofloat(a.get("lat"), -90, 90), tofloat(a.get("lng"), -180, 180)
    if lat is None and a.get("brgy") in BARANGAYS:
        lat, lng = BARANGAYS[a.get("brgy")]
    rad = toint(a.get("r")); rad = rad if rad in (5, 10, 25, 50) else 10
    vs = venue_cards(sport); by = {v["id"]: v for v in vs}; near, far = None, False
    if lat is not None and lng is not None:
        located = sorted(({**v, "km": km(lat, lng, v["lat"], v["lng"])} for v in vs if v["lat"] is not None), key=lambda v: v["km"])
        near = [v for v in located if v["km"] <= rad]
        if not near and located: near, far = located[:3], True   # nothing in range: show the closest few anyway
    cut = (local_now() - timedelta(days=30)).strftime(TS)
    pop = {r["venue_id"]: r["n"] for r in q("SELECT venue_id, COUNT(*) n FROM bookings WHERE status='paid' AND paid_at>=? GROUP BY venue_id", cut)}
    popular = [{**v, "nbk": pop[v["id"]]} for v in sorted((v for v in vs if v["id"] in pop), key=lambda v: (-pop[v["id"]], v["name"]))[:6]]
    seen = [by[i] for i in session.get("seen", []) if i in by]
    newest = sorted(vs, key=lambda v: -v["id"])[:6]
    keep = dict(lat="%.3f" % lat, lng="%.3f" % lng) if near is not None else {}
    return render_template("discover.html", sport=sport, near=near, far=far, rad=rad, keep=keep, popular=popular, seen=seen, newest=newest)

@app.post("/owner/venue/<int:id>/location")
@need("owner")
def venue_location(id):
    v = own_venue(id); f = request.form
    if f.get("clear"):
        ex("UPDATE venues SET lat=NULL, lng=NULL WHERE id=?", v["id"]); flash("Location removed. The venue no longer shows in \"Near you\".", "ok")
    else:
        pair = parse_coords(f.get("maplink"))
        lat, lng = pair if pair else (tofloat(f.get("lat"), -90, 90), tofloat(f.get("lng"), -180, 180))
        if lat is None or lng is None:
            flash("Paste a full Google Maps link, or enter a latitude (-90 to 90) and longitude (-180 to 180), or press \"Use my current location\".", "err")
        else:
            ex("UPDATE venues SET lat=?, lng=? WHERE id=?", round(lat, 6), round(lng, 6), v["id"])
            flash("Location saved. Players nearby can now find this venue in Discoveries.", "ok")
    return redirect(url_for("venue", id=v["id"]))

# ---------------------------------------------------------------- dashboards
def income(owner_id=None, month=None):
    """Income per venue; month ('YYYY-MM') limits it to bookings paid in that month."""
    a = ([month + "%"] if month else []) + ([owner_id] if owner_id else [])
    return q("SELECT v.id, v.name, COUNT(b.id) n, COALESCE(SUM(b.deposit),0) gross, COALESCE(SUM(b.fee),0) fee, "
             "COALESCE(SUM(b.deposit-b.fee),0) net FROM venues v LEFT JOIN bookings b ON b.venue_id=v.id AND b.status='paid' "
             + ("AND b.paid_at LIKE ? " if month else "") + ("WHERE v.owner_id=? " if owner_id else "") + "GROUP BY v.id ORDER BY v.name", *a)
def monthly(owner_id=None):
    """Last 12 months of paid bookings, newest first."""
    return q("SELECT substr(paid_at,1,7) m, COUNT(*) n, SUM(deposit) gross, SUM(fee) fee, SUM(deposit-fee) net FROM bookings "
             "WHERE status='paid'" + (" AND owner_id=?" if owner_id else "") + " GROUP BY m ORDER BY m DESC LIMIT 12", *([owner_id] if owner_id else []))
def get_month():
    m = request.args.get("month", "")
    return m if re.fullmatch(r"20\d\d-(0[1-9]|1[0-2])", m) else None

@app.get("/dashboard")
@need()
def dash():
    u = g.user; notes = q("SELECT * FROM notes WHERE user_id=? ORDER BY id DESC LIMIT 8", u["id"]); x = {"month": get_month()}
    if u["role"] == "captain":
        x["bks"] = q("SELECT * FROM bookings WHERE user_id=? ORDER BY id DESC", u["id"])
        t = today().isoformat()
        x["next"] = q("SELECT b.ref, s.day, s.hour, c.name cname, c.sport, v.name vname, v.address FROM bookings b JOIN slots s ON s.id=b.slot_id "
                      "JOIN courts c ON c.id=s.court_id JOIN venues v ON v.id=b.venue_id WHERE b.user_id=? AND b.status='paid' "
                      "AND (s.day>? OR (s.day=? AND s.hour>=?)) ORDER BY s.day, s.hour LIMIT 3", u["id"], t, t, local_now().hour)
    elif u["role"] == "owner":
        x["venues"] = q("SELECT * FROM venues WHERE owner_id=? ORDER BY name", u["id"])
        x["ligas"] = q("SELECT l.*, v.name vname, (SELECT COUNT(*) FROM bookings b WHERE b.liga_id=l.id AND b.status IN('pending','paid')) taken "
                       "FROM ligas l JOIN venues v ON v.id=l.venue_id WHERE l.owner_id=? ORDER BY l.starts", u["id"])
        x["bks"] = q("SELECT b.*, u.name cap FROM bookings b JOIN users u ON u.id=b.user_id WHERE b.owner_id=? ORDER BY b.id DESC", u["id"])
        x["inc"] = income(u["id"], x["month"]); x["mon"] = monthly(u["id"]); x["teams"] = liga_teams([l["id"] for l in x["ligas"]])
    else:
        x["inc"] = income(None, x["month"]); x["mon"] = monthly()
        x["tot"] = one("SELECT COUNT(*) n, COALESCE(SUM(deposit),0) gross, COALESCE(SUM(fee),0) fee, "
                       "COALESCE(SUM(CASE WHEN payout_at IS NULL THEN deposit-fee END),0) due, "
                       "COALESCE(SUM(CASE WHEN payout_at IS NOT NULL THEN deposit-fee END),0) sent FROM bookings WHERE status='paid'")
        x["users"] = q("SELECT " + UCOLS + " FROM users ORDER BY role, name"); x["resetlink"] = session.pop("resetlink", None); x["mail_ok"] = mail_ready()
        x["bks"] = q("SELECT b.*, o.name oname FROM bookings b JOIN users o ON o.id=b.owner_id WHERE b.status='paid' ORDER BY b.id DESC")
    return render_template("dash.html", notes=notes, **x)

# ---------------------------------------------------------------- venues, calendar, owner tools
def get_day():
    lo, hi = today(), today() + timedelta(days=30)
    try: d = datetime.strptime(request.args.get("day", ""), "%Y-%m-%d").date()
    except ValueError: d = lo
    return min(max(d, lo), hi), lo, hi
def nav_days(d, lo, hi):
    """Previous / next day links for the calendars (None at the ends of the 30-day window)."""
    return dict(prev=(d - timedelta(days=1)).isoformat() if d > lo else None, next=(d + timedelta(days=1)).isoformat() if d < hi else None)

@app.get("/venue/<int:id>")
def venue(id):
    v = one("SELECT * FROM venues WHERE id=?", id) or abort(404)
    d, lo, hi = get_day(); day = d.isoformat(); ensure_slots(v, day)
    courts = q("SELECT * FROM courts WHERE venue_id=? ORDER BY id", id)
    grid = {c["id"]: {} for c in courts}
    for s in q("SELECT s.* FROM slots s JOIN courts c ON c.id=s.court_id WHERE c.venue_id=? AND s.day=?", id, day):
        grid[s["court_id"]][s["hour"]] = dict(s, past=past(day, s["hour"]))
    mine = bool(g.user and g.user["id"] == v["owner_id"])
    session["seen"] = ([id] + [i for i in session.get("seen", []) if i != id])[:6]   # "Recently viewed" in Discoveries
    owner = one("SELECT id, name, photo_v, active FROM users WHERE id=?", v["owner_id"])
    rev = venue_reviews(id)
    return render_template("venue.html", v=v, day=day, lo=lo.isoformat(), hi=hi.isoformat(), courts=courts, owner=owner,
                                                      photos=court_photos(id), MAX_PHOTOS=MAX_PHOTOS, grid=grid, hours=range(v["open_h"], v["close_h"]), mine=mine, **rev, **nav_days(d, lo, hi))

@app.get("/play")
def play():
    """Step 1 of booking: choose a type of court."""
    rows = {r["sport"]: r for r in q("SELECT sport, COUNT(*) courts, COUNT(DISTINCT venue_id) venues, MIN(rate) low FROM courts GROUP BY sport")}
    return render_template("play.html", rows=rows)

@app.get("/play/<sport>")
def play_sport(sport):
    """Step 2: every venue/court of that sport with its open hours for the chosen day; one click books a slot."""
    if sport not in SPORTS: abort(404)
    d, lo, hi = get_day(); day = d.isoformat(); out = []
    for v in q("SELECT DISTINCT v.* FROM venues v JOIN courts c ON c.venue_id=v.id WHERE c.sport=? ORDER BY v.name", sport):
        ensure_slots(v, day); cl = []
        for c in q("SELECT * FROM courts WHERE venue_id=? AND sport=? ORDER BY id", v["id"], sport):
            sl = [dict(x) for x in q("SELECT * FROM slots WHERE court_id=? AND day=? AND hour>=? AND hour<? ORDER BY hour", c["id"], day, v["open_h"], v["close_h"])]
            sl = [x for x in sl if not past(day, x["hour"])]
            cl.append({"c": c, "slots": sl, "free": sum(1 for x in sl if x["status"] == "open")})
        out.append({"v": v, "courts": cl})
    days = [{"iso": (lo + timedelta(days=i)).isoformat(), "label": "Today" if i == 0 else "Tomorrow" if i == 1 else (lo + timedelta(days=i)).strftime("%a %b %d")} for i in range(7)]
    return render_template("play_sport.html", sport=sport, day=day, lo=lo.isoformat(), hi=hi.isoformat(), days=days, out=out)

def own_venue(vid):
    return one("SELECT * FROM venues WHERE id=? AND owner_id=?", vid, g.user["id"]) or abort(403)

@app.post("/owner/venue")
@need("owner")
def add_venue():
    f = request.form; name, addr = f.get("name", "").strip(), f.get("address", "").strip()
    o, c = toint(f.get("open_h")), toint(f.get("close_h"))
    if not (2 <= len(name) <= 80 and 3 <= len(addr) <= 160): flash("Enter a venue name and address.", "err")
    elif o is None or c is None or not (0 <= o < c <= 24): flash("Opening hour must be before closing hour (0-24).", "err")
    else:
        ex("INSERT INTO venues(owner_id,name,address,open_h,close_h) VALUES(?,?,?,?,?)", g.user["id"], name, addr, o, c)
        flash("Venue added. Now add its courts.", "ok")
    return redirect(url_for("dash"))

@app.post("/owner/court")
@need("owner")
def add_court():
    f = request.form; v = own_venue(toint(f.get("venue_id")) or 0); name = f.get("name", "").strip(); r = cents(f.get("rate"))
    if not 1 <= len(name) <= 40 or f.get("sport") not in SPORTS or r is None: flash("Check the court name, sport and hourly rate (P1-P100,000).", "err")
    else: ex("INSERT INTO courts(venue_id,name,sport,rate) VALUES(?,?,?,?)", v["id"], name, f["sport"], r); flash("Court added.", "ok")
    return redirect(url_for("venue", id=v["id"]))

@app.post("/owner/court/<int:id>/photo")
@need("owner")
def add_photo(id):
    c = one("SELECT * FROM courts WHERE id=?", id) or abort(404)
    own_venue(c["venue_id"])
    # the browser shrinks the picture to a JPEG before upload (see base.html), so no image library is needed here
    try: data = base64.b64decode(request.form.get("photo", ""), validate=True)
    except (ValueError, TypeError): data = b""
    if not (1000 <= len(data) <= 230_000 and data[:3] == b"\xff\xd8\xff" and data.rstrip(b"\0")[-2:] == b"\xff\xd9"):
        flash("That picture could not be used. Choose a JPG or PNG photo and try again.", "err")
    elif len(court_photos(c["venue_id"]).get(id, [])) >= MAX_PHOTOS:
        flash("A court can have up to %d photos. Remove one first." % MAX_PHOTOS, "err")
    else:
        name = secrets.token_hex(16) + ".jpg"   # never use the uploaded file name
        os.makedirs(photo_path(""), exist_ok=True)
        with open(photo_path(name), "wb") as f: f.write(data)
        ex("INSERT INTO court_photos(court_id,file,data) VALUES(?,?,?)", id, name, data)
        flash("Photo added to %s." % c["name"], "ok")
    return redirect(url_for("venue", id=c["venue_id"], _anchor="photos"))

@app.post("/owner/photo/<int:id>/delete")
@need("owner")
def delete_photo(id):
    p = one("SELECT p.*, c.venue_id FROM court_photos p JOIN courts c ON c.id=p.court_id WHERE p.id=?", id) or abort(404)
    own_venue(p["venue_id"])
    ex("DELETE FROM court_photos WHERE id=?", id)
    try: os.remove(photo_path(p["file"]))
    except FileNotFoundError: pass
    flash("Photo removed.", "ok")
    return redirect(url_for("venue", id=p["venue_id"], _anchor="photos"))

@app.post("/owner/slot/<int:id>/toggle")
@need("owner")
def toggle_slot(id):
    s = one("SELECT s.*, v.owner_id, v.id vid FROM slots s JOIN courts c ON c.id=s.court_id JOIN venues v ON v.id=c.venue_id WHERE s.id=?", id) or abort(404)
    if s["owner_id"] != g.user["id"]: abort(403)
    if past(s["day"], s["hour"]): flash("That time has already passed.", "err")
    elif s["status"] == "open": ex("UPDATE slots SET status='closed' WHERE id=? AND status='open'", id)
    elif s["status"] == "closed": ex("UPDATE slots SET status='open' WHERE id=? AND status='closed'", id)
    else: flash("Pending or booked slots cannot be changed.", "err")
    return redirect(url_for("venue", id=s["vid"], day=s["day"]))

@app.post("/owner/liga")
@need("owner")
def add_liga():
    f = request.form; v = own_venue(toint(f.get("venue_id")) or 0); name = f.get("name", "").strip()
    fee, m = cents(f.get("fee")), toint(f.get("max_teams")); st = f.get("starts", "")
    try: ok_date = datetime.strptime(st, "%Y-%m-%d").date() >= today()
    except ValueError: ok_date = False
    if not (2 <= len(name) <= 80 and f.get("sport") in SPORTS and fee and m and 2 <= m <= 64 and ok_date):
        flash("Check the liga name, sport, start date (today or later), fee and team limit (2-64).", "err")
    else:
        ex("INSERT INTO ligas(owner_id,venue_id,name,sport,starts,fee,max_teams) VALUES(?,?,?,?,?,?,?)", g.user["id"], v["id"], name, f["sport"], st, fee, m)
        flash("Liga created.", "ok")
    return redirect(url_for("dash"))

# ---- owner: edit and delete
@app.post("/owner/venue/<int:id>/edit")
@need("owner")
def edit_venue(id):
    v = own_venue(id); f = request.form; name, addr = f.get("name", "").strip(), f.get("address", "").strip()
    o, cl = toint(f.get("open_h")), toint(f.get("close_h"))
    if not (2 <= len(name) <= 80 and 3 <= len(addr) <= 160): flash("Enter a venue name and address.", "err")
    elif o is None or cl is None or not (0 <= o < cl <= 24): flash("Opening hour must be before closing hour (0-24).", "err")
    elif one("SELECT COUNT(*) FROM bookings b JOIN slots s ON s.id=b.slot_id JOIN courts c ON c.id=s.court_id "
             "WHERE c.venue_id=? AND b.status IN('pending','paid') AND s.day>=? AND (s.hour<? OR s.hour>=?)",
             id, today().isoformat(), o, cl)[0]:
        flash("Some upcoming bookings fall outside those hours. Move or finish them first, or keep the hours wider.", "err")
    else:
        ex("UPDATE venues SET name=?, address=?, open_h=?, close_h=? WHERE id=?", name, addr, o, cl, id); flash("Venue updated.", "ok")
    return redirect(url_for("venue", id=id))

@app.post("/owner/court/<int:id>/edit")
@need("owner")
def edit_court(id):
    c = one("SELECT * FROM courts WHERE id=?", id) or abort(404); own_venue(c["venue_id"])
    name = request.form.get("name", "").strip(); r = cents(request.form.get("rate")); sport = request.form.get("sport")
    if not 1 <= len(name) <= 40 or sport not in SPORTS or r is None: flash("Check the court name, sport and hourly rate (P1-P100,000).", "err")
    else:
        ex("UPDATE courts SET name=?, sport=?, rate=? WHERE id=?", name, sport, r, id)
        flash("Court updated. New rate applies to future bookings only.", "ok")
    return redirect(url_for("venue", id=c["venue_id"]))

@app.post("/owner/court/<int:id>/delete")
@need("owner")
def delete_court(id):
    c = one("SELECT * FROM courts WHERE id=?", id) or abort(404); own_venue(c["venue_id"])
    back = redirect(url_for("venue", id=c["venue_id"]))
    if request.form.get("confirm") != "1": flash("Tick the box to confirm the delete.", "err"); return back
    with tx() as d:
        if d.execute("SELECT COUNT(*) FROM bookings b JOIN slots s ON s.id=b.slot_id WHERE s.court_id=? AND b.status IN('pending','paid')", (id,)).fetchone()[0]:
            flash("This court has paid or pending bookings (kept for your income reports), so it cannot be deleted. Close its slots instead.", "err")
            return back
        files = [r["file"] for r in d.execute("SELECT file FROM court_photos WHERE court_id=?", (id,)).fetchall()]
        d.execute("DELETE FROM bookings WHERE slot_id IN (SELECT id FROM slots WHERE court_id=?)", (id,))   # failed/expired holds only
        d.execute("DELETE FROM slots WHERE court_id=?", (id,))
        d.execute("DELETE FROM court_photos WHERE court_id=?", (id,))
        d.execute("DELETE FROM courts WHERE id=?", (id,))
    for fn in files:
        try: os.remove(photo_path(fn))
        except FileNotFoundError: pass
    flash("Court deleted.", "ok")
    return back

@app.post("/owner/liga/<int:id>/edit")
@need("owner")
def edit_liga(id):
    l = one("SELECT * FROM ligas WHERE id=? AND owner_id=?", id, g.user["id"]) or abort(403)
    f = request.form; name = f.get("name", "").strip(); fee, m = cents(f.get("fee")), toint(f.get("max_teams")); st = f.get("starts", "")
    taken = one("SELECT COUNT(*) FROM bookings WHERE liga_id=? AND status IN('pending','paid')", id)[0]
    try: ok_date = st == l["starts"] or datetime.strptime(st, "%Y-%m-%d").date() >= today()
    except ValueError: ok_date = False
    if not (2 <= len(name) <= 80 and fee and m and 2 <= m <= 64 and ok_date): flash("Check the liga name, start date, fee and team limit (2-64).", "err")
    elif m < taken: flash("%d teams are already registered, so the limit cannot go below that." % taken, "err")
    elif taken and fee != l["fee"]: flash("The fee cannot change after teams have registered.", "err")
    else:
        ex("UPDATE ligas SET name=?, starts=?, fee=?, max_teams=? WHERE id=?", name, st, fee, m, id); flash("Liga updated.", "ok")
    return redirect(url_for("dash"))

@app.post("/owner/liga/<int:id>/delete")
@need("owner")
def delete_liga(id):
    one("SELECT 1 FROM ligas WHERE id=? AND owner_id=?", id, g.user["id"]) or abort(403)
    if request.form.get("confirm") != "1": flash("Tick the box to confirm the delete.", "err"); return redirect(url_for("dash"))
    with tx() as d:
        if d.execute("SELECT COUNT(*) FROM bookings WHERE liga_id=? AND status IN('pending','paid')", (id,)).fetchone()[0]:
            flash("Teams have registered or are paying, so this liga cannot be deleted.", "err")
        else:
            d.execute("DELETE FROM bookings WHERE liga_id=?", (id,)); d.execute("DELETE FROM ligas WHERE id=?", (id,)); flash("Liga deleted.", "ok")
    return redirect(url_for("dash"))

# ---------------------------------------------------------------- booking (Fig. 2) and payment (Fig. 3)
def new_ref(): return "PC-" + secrets.token_hex(4).upper()
def holds(d): return d.execute("SELECT COUNT(*) FROM bookings WHERE user_id=? AND status='pending'", (g.user["id"],)).fetchone()[0]

@app.post("/book")
@need("captain")
def book():
    sid = toint(request.form.get("slot_id")) or 0; ref = new_ref()
    with tx() as d:
        s = d.execute("SELECT s.*, c.rate, c.name cname, v.name vname, v.id vid, v.owner_id FROM slots s JOIN courts c ON c.id=s.court_id "
                      "JOIN venues v ON v.id=c.venue_id WHERE s.id=?", (sid,)).fetchone()
        if not s: abort(404)
        back = url_for("venue", id=s["vid"], day=s["day"])
        if past(s["day"], s["hour"]): flash("That time has already passed.", "err"); return redirect(back)
        if holds(d) >= MAX_HOLDS: flash("You already have %d unpaid reservations. Pay or cancel one first." % MAX_HOLDS, "err"); return redirect(url_for("dash"))
        if d.execute("UPDATE slots SET status='pending' WHERE id=? AND status='open'", (sid,)).rowcount != 1:   # atomic lock
            flash("Sorry, that slot is no longer available.", "err"); return redirect(back)
        dep = (s["rate"] * DEPOSIT_PCT + 50) // 100; fee, _ = split_fee(dep)
        d.execute("INSERT INTO bookings(ref,user_id,owner_id,venue_id,kind,slot_id,label,deposit,fee,created) VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (ref, g.user["id"], s["owner_id"], s["vid"], "court", sid, "%s, %s on %s at %s" % (s["vname"], s["cname"], s["day"], hl(s["hour"])), dep, fee, now()))
    return redirect(url_for("pay", ref=ref))

@app.get("/ligas")
def ligas():
    ls = q("SELECT l.*, v.name vname, (SELECT COUNT(*) FROM bookings b WHERE b.liga_id=l.id AND b.status IN('pending','paid')) taken "
           "FROM ligas l JOIN venues v ON v.id=l.venue_id WHERE l.starts>=? ORDER BY l.starts", today().isoformat())
    return render_template("ligas.html", ligas=ls, teams=liga_teams([l["id"] for l in ls]))

def liga_teams(ids):
    """Paid teams per liga, in sign-up order: {liga_id: [team, ...]}."""
    out = {i: [] for i in ids}
    if ids:
        for r in q("SELECT liga_id, team FROM bookings WHERE kind='liga' AND status='paid' AND liga_id IN (%s) ORDER BY paid_at" % ",".join("?" * len(ids)), *ids):
            out[r["liga_id"]].append(r["team"])
    return out

@app.post("/liga/<int:id>/join")
@need("captain")
def join_liga(id):
    team = request.form.get("team", "").strip(); ref = new_ref()
    if not 2 <= len(team) <= 40: flash("Enter a team name (2-40 characters).", "err"); return redirect(url_for("ligas"))
    with tx() as d:
        l = d.execute("SELECT * FROM ligas WHERE id=?", (id,)).fetchone() or abort(404)
        taken = d.execute("SELECT COUNT(*) n FROM bookings WHERE liga_id=? AND status IN('pending','paid')", (id,)).fetchone()["n"]
        dup = d.execute("SELECT 1 FROM bookings WHERE liga_id=? AND status IN('pending','paid') AND lower(team)=lower(?)", (id, team)).fetchone()
        if l["starts"] < today().isoformat(): flash("This liga has already started.", "err"); return redirect(url_for("ligas"))
        if holds(d) >= MAX_HOLDS: flash("You already have %d unpaid reservations. Pay or cancel one first." % MAX_HOLDS, "err"); return redirect(url_for("dash"))
        if taken >= l["max_teams"]: flash("Liga is full.", "err"); return redirect(url_for("ligas"))
        if dup: flash("That team name is already registered in this liga.", "err"); return redirect(url_for("ligas"))
        fee, _ = split_fee(l["fee"])
        d.execute("INSERT INTO bookings(ref,user_id,owner_id,venue_id,kind,liga_id,team,label,deposit,fee,created) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                  (ref, g.user["id"], l["owner_id"], l["venue_id"], "liga", id, team, "Liga: %s, team %s" % (l["name"], team), l["fee"], fee, now()))
    return redirect(url_for("pay", ref=ref))

@app.route("/pay/<ref>", methods=["GET", "POST"])
@need("captain")
def pay(ref):
    b = one("SELECT * FROM bookings WHERE ref=? AND user_id=?", ref, g.user["id"]) or abort(404)
    if request.method == "POST":
        act = request.form.get("action")
        if act not in ("pay", "fail", "cancel"): abort(400)
        ok = act == "pay"
        if settle(b, ok): flash("Payment received. Booking confirmed!" if ok else "Payment failed. The slot was released." if act == "fail" else "Reservation cancelled. The slot was released.", "ok" if ok else "err")
        else: flash("This reservation is no longer pending (the %d-minute hold may have expired)." % HOLD_MIN, "err"); ok = False
        return redirect(url_for("booked", ref=ref) if ok else url_for("dash"))
    left = max(0, HOLD_MIN * 60 - int((local_now() - datetime.strptime(b["created"], TS)).total_seconds()))
    return render_template("pay.html", b=b, hold=HOLD_MIN, left=left)

@app.get("/booked/<ref>")
@need("captain")
def booked(ref):
    """Flowchart Fig. 3 end: confirmation the captain can show at the venue."""
    b = one("SELECT b.*, v.name vname, v.address, s.day, s.hour FROM bookings b JOIN venues v ON v.id=b.venue_id "
            "LEFT JOIN slots s ON s.id=b.slot_id WHERE b.ref=? AND b.user_id=?", ref, g.user["id"]) or abort(404)
    if b["status"] != "paid": return redirect(url_for("pay", ref=ref))
    return render_template("booked.html", b=b)

# ---- calendar file (.ics) for a confirmed court booking
def ics_escape(s):
    """Escape text for an .ics file: backslash, semicolon, comma and line breaks have special meaning there."""
    s = str(s or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
    return s.replace("\r\n", "\\n").replace("\n", "\\n").replace("\r", "\\n")
def ics_fold(line):
    """An .ics line may hold at most 75 bytes; a longer one continues on the next line after one space."""
    parts, cur = [], ""
    for ch in line:
        if len((cur + ch).encode()) > (74 if parts else 75): parts.append(cur); cur = ch
        else: cur += ch
    parts.append(cur)
    return "\r\n ".join(parts)
def make_ics(ref, label, venue, address, day, hour, stamp=None):
    """One-hour calendar event for a court booking. The venue's local time is converted to UTC so it is right in any calendar."""
    start = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=TZ) + timedelta(hours=hour)
    utc = lambda t: t.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//PlayCourt//Booking//EN", "CALSCALE:GREGORIAN", "METHOD:PUBLISH",
             "BEGIN:VEVENT", "UID:%s@playcourt" % ref, "DTSTAMP:" + utc(stamp or datetime.now(timezone.utc)),
             "DTSTART:" + utc(start), "DTEND:" + utc(start + timedelta(hours=1)),
             "SUMMARY:" + ics_escape(label), "LOCATION:" + ics_escape("%s, %s" % (venue, address)),
             "DESCRIPTION:" + ics_escape("PlayCourt booking %s. Show this reference to the caretaker when you arrive." % ref),
             "BEGIN:VALARM", "TRIGGER:-PT1H", "ACTION:DISPLAY", "DESCRIPTION:Your court booking starts in 1 hour", "END:VALARM",
             "END:VEVENT", "END:VCALENDAR"]
    return "\r\n".join(ics_fold(x) for x in lines) + "\r\n"

@app.get("/booked/<ref>/calendar.ics")
@need("captain")
def booked_ics(ref):
    """Download the confirmed booking as a calendar file (Google, Apple and Outlook calendars can all open it)."""
    b = one("SELECT b.ref, b.label, b.status, v.name vname, v.address, s.day, s.hour FROM bookings b JOIN venues v ON v.id=b.venue_id "
            "LEFT JOIN slots s ON s.id=b.slot_id WHERE b.ref=? AND b.user_id=?", ref, g.user["id"]) or abort(404)
    if b["status"] != "paid" or not b["day"]: abort(404)   # only paid court bookings have a date and time
    body = make_ics(b["ref"], b["label"], b["vname"], b["address"], b["day"], b["hour"])
    return Response(body, mimetype="text/calendar", headers={"Content-Disposition": 'attachment; filename="playcourt-%s.ics"' % b["ref"]})

# ---- venue reviews and star ratings
REVIEW_MAX = 500
def star_bar(n):
    """Five-star text (filled and empty stars) for a rating like 4.3, rounded to the nearest whole star."""
    k = max(0, min(5, int((n or 0) + 0.5)))
    return "\u2605" * k + "\u2606" * (5 - k)
app.add_template_filter(star_bar, "stars")
def rating_of(vid):
    """Average stars (one decimal) and number of reviews for a venue."""
    r = one("SELECT COUNT(*) n, AVG(stars) avg FROM reviews WHERE venue_id=?", vid)
    return {"n": r["n"], "avg": round(r["avg"], 1) if r["n"] else 0}
def played_here(uid, vid):
    """A captain may review a venue once a paid court booking there has started (so every review comes from a real booking)."""
    rows = q("SELECT s.day, s.hour FROM bookings b JOIN slots s ON s.id=b.slot_id WHERE b.user_id=? AND b.venue_id=? AND b.kind='court' AND b.status='paid'", uid, vid)
    return any(past(r["day"], r["hour"]) for r in rows)
def venue_reviews(vid):
    """Everything the venue page needs: average, latest reviews, and whether this visitor can write one."""
    rows = q("SELECT r.id, r.user_id, r.stars, r.body, r.created, u.name FROM reviews r JOIN users u ON u.id=r.user_id WHERE r.venue_id=? ORDER BY r.id DESC LIMIT 30", vid)
    cap = bool(g.user and g.user["role"] == "captain")
    return dict(rating=rating_of(vid), reviews=rows, review_max=REVIEW_MAX, can_review=cap and played_here(g.user["id"], vid),
                my_review=one("SELECT * FROM reviews WHERE venue_id=? AND user_id=?", vid, g.user["id"]) if cap else None)

@app.post("/venue/<int:id>/review")
@need("captain")
def review_venue(id):
    """Add or update the signed-in captain's review (one per venue)."""
    v = one("SELECT id, name, owner_id FROM venues WHERE id=?", id) or abort(404)
    stars = toint(request.form.get("stars")); body = request.form.get("body", "").strip()
    if stars is None or not 1 <= stars <= 5: flash("Choose a rating from 1 to 5 stars.", "err")
    elif len(body) > REVIEW_MAX: flash("Keep your comment under %d characters." % REVIEW_MAX, "err")
    elif not played_here(g.user["id"], id): flash("You can review a venue after you have played there.", "err")
    else:
        with tx() as d:
            if d.execute("UPDATE reviews SET stars=?, body=?, created=? WHERE venue_id=? AND user_id=?", (stars, body or None, now(), id, g.user["id"])).rowcount:
                flash("Your review was updated.", "ok")
            else:
                d.execute("INSERT INTO reviews(venue_id,user_id,stars,body,created) VALUES(?,?,?,?,?)", (id, g.user["id"], stars, body or None, now()))
                note(d, v["owner_id"], "New review for %s: %d out of 5 stars." % (v["name"], stars))   # only for a new review, not every edit
                flash("Thanks! Your review was posted.", "ok")
    return redirect(url_for("venue", id=id) + "#reviews")

@app.post("/review/<int:id>/delete")
@need()
def delete_review(id):
    """A reviewer can remove their own review; the admin can remove any review."""
    r = one("SELECT * FROM reviews WHERE id=?", id) or abort(404)
    if r["user_id"] != g.user["id"] and g.user["role"] != "admin": abort(403)
    ex("DELETE FROM reviews WHERE id=?", id); flash("Review deleted.", "ok")
    return redirect(url_for("venue", id=r["venue_id"]) + "#reviews")

# ---------------------------------------------------------------- admin
@app.post("/admin/user/<int:id>/toggle")
@need("admin")
def toggle_user(id):
    u = one("SELECT * FROM users WHERE id=?", id) or abort(404)
    if u["role"] == "admin": flash("Administrator accounts cannot be disabled here.", "err")
    else: ex("UPDATE users SET active=1-active WHERE id=?", id); flash("Account updated.", "ok")
    return redirect(url_for("dash"))

@app.post("/admin/user/<int:id>/verify")
@need("admin")
def admin_verify(id):
    """Confirm someone's email by hand (for example when email is not set up yet)."""
    one("SELECT 1 FROM users WHERE id=?", id) or abort(404)
    ex("UPDATE users SET verified=1 WHERE id=?", id); ex("DELETE FROM email_tokens WHERE user_id=? AND kind='verify'", id)
    flash("Email marked as confirmed. They can log in now.", "ok")
    return redirect(url_for("dash") + "#users")

@app.post("/admin/user/<int:id>/reset")
@need("admin")
def admin_reset(id):
    """Creates a one-time password reset link for a user who lost their recovery code."""
    u = one("SELECT * FROM users WHERE id=?", id) or abort(404)
    if u["role"] == "admin": flash("Administrators change their password from their own profile.", "err"); return redirect(url_for("dash"))
    with tx() as d: t = issue_token(d, id, "reset", RESET_MIN)
    link = url_for("reset", token=t, _external=True)
    if os.environ.get("PLAYCOURT_HTTPS") == "1": link = link.replace("http://", "https://", 1)
    session["resetlink"] = {"name": u["name"], "email": u["email"], "url": link}
    return redirect(url_for("dash") + "#users")

@app.post("/admin/payout/<int:id>")
@need("admin")
def payout(id):
    with tx() as d:   # release + owner notification succeed or fail together
        n = d.execute("UPDATE bookings SET payout_at=? WHERE id=? AND status='paid' AND payout_at IS NULL", (now(), id)).rowcount
        if n:
            b = d.execute("SELECT * FROM bookings WHERE id=?", (id,)).fetchone()
            note(d, b["owner_id"], "Payout of %s for %s has been released." % (peso(b["deposit"] - b["fee"]), b["ref"]))
    flash("Payout marked as released." if n else "Nothing to release.", "ok" if n else "err")
    return redirect(url_for("dash"))

# ---------------------------------------------------------------- bootstrap
def init(demo=False):
    c = database.create()
    if not c.execute("SELECT 1 FROM users WHERE role='admin'").fetchone():
        pw = os.environ.get("PLAYCOURT_ADMIN_PASSWORD") or secrets.token_urlsafe(9)
        c.execute("INSERT INTO users(name,email,pw,role) VALUES('Administrator','admin@playcourt.ph',?,'admin')", (generate_password_hash(pw),))
        print("\n  Admin login -> admin@playcourt.ph / %s\n" % pw)
    if demo and not c.execute("SELECT 1 FROM users WHERE email='owner@demo.ph'").fetchone():
        h = lambda p: generate_password_hash(p)
        c.execute("INSERT INTO users(name,email,pw,role) VALUES('Demo Owner','owner@demo.ph',?,'owner'),('Demo Captain','captain@demo.ph',?,'captain')", (h("demo1234"), h("demo1234")))
        oid = c.execute("SELECT id FROM users WHERE email='owner@demo.ph'").fetchone()[0]
        vid = c.execute("INSERT INTO venues(owner_id,name,address,open_h,close_h,lat,lng) VALUES(?,?,?,?,?,?,?)",
                        (oid, "Tagum Hoops Center", "Apokon Road, Tagum City", 8, 22, 7.4478, 125.8078)).lastrowid
        for court in ((vid, "Court A", "Basketball", 60000), (vid, "Court B", "Pickleball", 40000)):
            c.execute("INSERT INTO courts(venue_id,name,sport,rate) VALUES(?,?,?,?)", court)
        c.execute("INSERT INTO ligas(owner_id,venue_id,name,sport,starts,fee,max_teams) VALUES(?,?,?,?,?,?,?)",
                  (oid, vid, "Tagum Summer Liga", "Basketball", (today() + timedelta(days=21)).isoformat(), 150000, 8))
        print("  Demo logins (password demo1234): owner@demo.ph, captain@demo.ph\n")
    c.close()

init(demo="--demo" in sys.argv)
if (BREVO_KEY or SMTP_HOST) and not (MAIL_FROM and BASE_URL):
    print("\n  [PlayCourt] Email needs MAIL_FROM and PLAYCOURT_BASE_URL too (your public https address). Until they are set, sign-up is blocked (except on localhost with both set).\n")

if __name__ == "__main__":
    app.run(host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", "5000")), debug=False)