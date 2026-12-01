"""PostDesk data layer. Plain SQLite, no AI anywhere."""
import os
import re
import sqlite3
import secrets
import hashlib
import hmac
import datetime as dt

DB_PATH = os.environ.get("DB_PATH", os.path.join(os.path.dirname(__file__), "postdesk.db"))

STATUSES = ["draft", "pending_approval", "approved", "changes_requested", "published"]
PLATFORM_LIMITS = {
    "instagram": 2200,
    "linkedin": 3000,
    "x": 280,
    "facebook": 63206,
    "threads": 500,
    "tiktok": 2200,
}
PLATFORM_ALIASES = {"twitter": "x", "ig": "instagram", "insta": "instagram", "fb": "facebook"}
EDITABLE = ["platform", "content", "hashtags", "scheduled_date", "scheduled_time", "image_idea"]


def conn():
    c = sqlite3.connect(DB_PATH, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys = ON")
    return c


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def hash_pw(password, salt=None):
    salt = salt or secrets.token_hex(8)
    h = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 100_000).hex()
    return f"{salt}${h}"


def check_pw(password, stored):
    try:
        salt, _ = stored.split("$", 1)
    except ValueError:
        return False
    return hmac.compare_digest(hash_pw(password, salt), stored)


def init():
    with conn() as c:
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS workspaces (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                username TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                token TEXT NOT NULL UNIQUE,
                public_slug TEXT NOT NULL UNIQUE,
                brand_name TEXT DEFAULT '',
                brand_voice TEXT DEFAULT '',
                audience TEXT DEFAULT '',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS posts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                workspace_id INTEGER NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
                platform TEXT NOT NULL,
                content TEXT NOT NULL,
                hashtags TEXT DEFAULT '',
                scheduled_date TEXT NOT NULL,
                scheduled_time TEXT DEFAULT '10:00',
                image_idea TEXT DEFAULT '',
                status TEXT NOT NULL DEFAULT 'draft',
                client_comment TEXT DEFAULT '',
                created_by TEXT DEFAULT 'claude',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_posts_ws ON posts(workspace_id, scheduled_date);
            """
        )
    seed_demo()


# ---------- workspaces ----------
def create_workspace(name, username, password, token=None, slug=None):
    username = username.strip().lower()
    if not re.fullmatch(r"[a-z0-9_.-]{3,32}", username):
        raise ValueError("Username must be 3-32 chars: letters, numbers, . _ -")
    if len(password) < 6:
        raise ValueError("Password must be at least 6 characters")
    if not name.strip():
        raise ValueError("Workspace name is required")
    token = token or secrets.token_urlsafe(24)
    slug = slug or secrets.token_urlsafe(9)
    try:
        with conn() as c:
            cur = c.execute(
                "INSERT INTO workspaces(name,username,password_hash,token,public_slug,brand_name,created_at)"
                " VALUES(?,?,?,?,?,?,?)",
                (name.strip(), username, hash_pw(password), token, slug, name.strip(), now()),
            )
            return cur.lastrowid
    except sqlite3.IntegrityError:
        raise ValueError("That username is already taken")


def verify_login(username, password):
    with conn() as c:
        row = c.execute("SELECT * FROM workspaces WHERE username=?", (username.strip().lower(),)).fetchone()
    if row and check_pw(password, row["password_hash"]):
        return row["id"]
    return None


def ws_by_id(ws_id):
    with conn() as c:
        return c.execute("SELECT * FROM workspaces WHERE id=?", (ws_id,)).fetchone()


def ws_by_token(token):
    with conn() as c:
        return c.execute("SELECT * FROM workspaces WHERE token=?", (token,)).fetchone()


def ws_by_slug(slug):
    with conn() as c:
        return c.execute("SELECT * FROM workspaces WHERE public_slug=?", (slug,)).fetchone()


def set_brand(ws_id, brand_name=None, voice=None, audience=None):
    with conn() as c:
        if brand_name is not None:
            c.execute("UPDATE workspaces SET brand_name=? WHERE id=?", (brand_name.strip(), ws_id))
        if voice is not None:
            c.execute("UPDATE workspaces SET brand_voice=? WHERE id=?", (voice.strip(), ws_id))
        if audience is not None:
            c.execute("UPDATE workspaces SET audience=? WHERE id=?", (audience.strip(), ws_id))
    w = ws_by_id(ws_id)
    return {"brand_name": w["brand_name"], "brand_voice": w["brand_voice"], "audience": w["audience"]}


# ---------- posts ----------
def norm_platform(p):
    p = (p or "").strip().lower()
    p = PLATFORM_ALIASES.get(p, p)
    if p not in PLATFORM_LIMITS:
        raise ValueError(f"platform must be one of: {', '.join(PLATFORM_LIMITS)}")
    return p


def norm_hashtags(h):
    if h is None:
        return ""
    if isinstance(h, str):
        parts = re.split(r"[\s,]+", h.strip())
    else:
        parts = [str(x) for x in h]
    tags = []
    for t in parts:
        t = t.strip().lstrip("#")
        if t:
            tags.append("#" + t)
    return " ".join(tags)


def norm_date(d):
    try:
        return dt.date.fromisoformat(str(d).strip()).isoformat()
    except ValueError:
        raise ValueError("scheduled_date must be YYYY-MM-DD")


def norm_time(t):
    t = (str(t).strip() if t else "10:00")
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", t):
        raise ValueError("scheduled_time must be HH:MM (24h)")
    return t


def _clean(fields):
    out = {}
    if "platform" in fields:
        out["platform"] = norm_platform(fields["platform"])
    if "content" in fields:
        content = str(fields["content"] or "").strip()
        if not content:
            raise ValueError("content cannot be empty")
        out["content"] = content
    if "hashtags" in fields:
        out["hashtags"] = norm_hashtags(fields["hashtags"])
    if "scheduled_date" in fields:
        out["scheduled_date"] = norm_date(fields["scheduled_date"])
    if "scheduled_time" in fields:
        out["scheduled_time"] = norm_time(fields["scheduled_time"])
    if "image_idea" in fields:
        out["image_idea"] = str(fields["image_idea"] or "").strip()
    return out


def row_to_post(r):
    d = dict(r)
    d["char_limit"] = PLATFORM_LIMITS.get(d["platform"])
    d["char_count"] = len(d["content"])
    d["over_limit"] = d["char_count"] > (d["char_limit"] or 10**9)
    return d


def add_posts(ws_id, posts, created_by="claude"):
    created, errors = [], []
    with conn() as c:
        for i, p in enumerate(posts):
            try:
                if not isinstance(p, dict):
                    raise ValueError("each post must be an object")
                for req in ("platform", "content", "scheduled_date"):
                    if not p.get(req):
                        raise ValueError(f"{req} is required")
                f = _clean(p)
                ts = now()
                cur = c.execute(
                    "INSERT INTO posts(workspace_id,platform,content,hashtags,scheduled_date,scheduled_time,"
                    "image_idea,status,created_by,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        ws_id, f["platform"], f["content"], f.get("hashtags", ""), f["scheduled_date"],
                        f.get("scheduled_time", "10:00"), f.get("image_idea", ""), "draft", created_by, ts, ts,
                    ),
                )
                created.append(row_to_post(c.execute("SELECT * FROM posts WHERE id=?", (cur.lastrowid,)).fetchone()))
            except ValueError as e:
                errors.append({"index": i, "error": str(e)})
    return created, errors


def list_posts(ws_id, status=None, month=None):
    q = "SELECT * FROM posts WHERE workspace_id=?"
    args = [ws_id]
    if status:
        if status not in STATUSES:
            raise ValueError(f"status must be one of: {', '.join(STATUSES)}")
        q += " AND status=?"
        args.append(status)
    if month:
        if not re.fullmatch(r"\d{4}-\d{2}", month):
            raise ValueError("month must be YYYY-MM")
        q += " AND scheduled_date LIKE ?"
        args.append(month + "-%")
    q += " ORDER BY scheduled_date, scheduled_time, id"
    with conn() as c:
        return [row_to_post(r) for r in c.execute(q, args).fetchall()]


def get_post(ws_id, post_id):
    with conn() as c:
        r = c.execute("SELECT * FROM posts WHERE id=? AND workspace_id=?", (post_id, ws_id)).fetchone()
    return row_to_post(r) if r else None


def update_post(ws_id, post_id, fields):
    cur = get_post(ws_id, post_id)
    if not cur:
        raise ValueError(f"post {post_id} not found")
    f = _clean({k: v for k, v in fields.items() if k in EDITABLE and v is not None})
    if not f:
        raise ValueError("nothing to update")
    sets = ", ".join(f"{k}=?" for k in f)
    args = list(f.values())
    # editing something the client already reacted to puts it back to draft
    if cur["status"] in ("approved", "changes_requested", "pending_approval") and set(f) & {
        "content", "hashtags", "scheduled_date", "scheduled_time", "platform", "image_idea",
    }:
        sets += ", status='draft'"
    sets += ", updated_at=?"
    args.append(now())
    with conn() as c:
        c.execute(f"UPDATE posts SET {sets} WHERE id=? AND workspace_id=?", args + [post_id, ws_id])
    return get_post(ws_id, post_id)


def set_status(ws_id, post_id, status):
    if status not in ("draft", "published"):
        raise ValueError("status can only be set to draft or published here")
    with conn() as c:
        c.execute(
            "UPDATE posts SET status=?, updated_at=? WHERE id=? AND workspace_id=?",
            (status, now(), post_id, ws_id),
        )
    return get_post(ws_id, post_id)


def delete_post(ws_id, post_id):
    with conn() as c:
        cur = c.execute("DELETE FROM posts WHERE id=? AND workspace_id=?", (post_id, ws_id))
        return cur.rowcount > 0


def send_for_approval(ws_id, post_ids=None):
    with conn() as c:
        if post_ids:
            marks = ",".join("?" * len(post_ids))
            cur = c.execute(
                f"UPDATE posts SET status='pending_approval', client_comment='', updated_at=? "
                f"WHERE workspace_id=? AND status IN ('draft','changes_requested') AND id IN ({marks})",
                [now(), ws_id, *post_ids],
            )
        else:
            cur = c.execute(
                "UPDATE posts SET status='pending_approval', client_comment='', updated_at=? "
                "WHERE workspace_id=? AND status='draft'",
                (now(), ws_id),
            )
        return cur.rowcount


def client_decide(ws_id, post_id, decision, comment=""):
    if decision not in ("approve", "changes"):
        raise ValueError("bad decision")
    status = "approved" if decision == "approve" else "changes_requested"
    with conn() as c:
        c.execute(
            "UPDATE posts SET status=?, client_comment=?, updated_at=? "
            "WHERE id=? AND workspace_id=? AND status IN ('pending_approval','approved','changes_requested')",
            (status, (comment or "").strip()[:1000], now(), post_id, ws_id),
        )


def approve_all_pending(ws_id):
    with conn() as c:
        c.execute(
            "UPDATE posts SET status='approved', updated_at=? WHERE workspace_id=? AND status='pending_approval'",
            (now(), ws_id),
        )


def summary(ws_id):
    with conn() as c:
        rows = c.execute(
            "SELECT status, COUNT(*) n FROM posts WHERE workspace_id=? GROUP BY status", (ws_id,)
        ).fetchall()
    counts = {s: 0 for s in STATUSES}
    for r in rows:
        counts[r["status"]] = r["n"]
    counts["total"] = sum(counts.values())
    return counts


CSV_COLUMNS = ["date", "time", "platform", "status", "content", "hashtags", "image_idea", "client_comment"]


def export_rows(ws_id):
    return [
        [p["scheduled_date"], p["scheduled_time"], p["platform"], p["status"], p["content"],
         p["hashtags"], p["image_idea"], p["client_comment"]]
        for p in list_posts(ws_id)
    ]


# ---------- demo seed ----------
def seed_demo():
    token = os.environ.get("DEMO_TOKEN", "demo-postdesk-token")
    with conn() as c:
        exists = c.execute("SELECT id FROM workspaces WHERE username='demo'").fetchone()
    if exists:
        return
    ws_id = create_workspace("Brew & Bloom Cafe", "demo", "demo1234", token=token, slug="demo-review")
    set_brand(
        ws_id,
        "Brew & Bloom Cafe",
        "Warm, playful, a little witty. Short sentences. Never pushy.",
        "Students and remote workers in Bengaluru who want a cozy place to work",
    )
    today = dt.date.today()
    seed = [
        ("instagram", "Monday needs a hug. We have cardamom lattes. Come say hi before 11am for a free cookie.",
         "#BrewAndBloom #BengaluruCafe #MondayMood", 1, "Latte art with a cookie on the side, morning light"),
        ("linkedin", "Remote work is lonelier than it looks. Our cafe now has a quiet co-working corner with fast wifi and unlimited filter coffee. Bring a laptop and stay a while.",
         "#RemoteWork #Coworking #Bengaluru", 3, "Photo of the quiet corner with laptops and plants"),
        ("x", "Hot take: the best study playlist is the sound of a coffee grinder. Fight us.",
         "#CafeLife", 5, ""),
    ]
    add_posts(ws_id, [
        {"platform": p, "content": t, "hashtags": h, "scheduled_date": (today + dt.timedelta(days=d)).isoformat(),
         "image_idea": i}
        for p, t, h, d, i in seed
    ], created_by="seed")
