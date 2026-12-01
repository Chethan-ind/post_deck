"""PostDesk: a social media content calendar that Claude fills through MCP.

There is NO AI inside this app. Claude (on the customer's own plan) writes the posts and
sends them here via MCP tools. This app stores them, lets a human edit, gets client approval
through a public link, and exports the final calendar.
"""
import csv
import io
import os
import contextvars
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Form
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse, Response
from fastapi.templating import Jinja2Templates
from itsdangerous import URLSafeSerializer, BadSignature
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings

import db

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SECRET_KEY = os.environ.get("SECRET_KEY", "dev-only-change-me")
signer = URLSafeSerializer(SECRET_KEY, salt="postdesk-session")
templates = Jinja2Templates(directory=os.path.join(BASE_DIR, "templates"))

# ----------------------------------------------------------------------------
# MCP server (the "plug" between Claude and this app)
# ----------------------------------------------------------------------------
current_ws: contextvars.ContextVar = contextvars.ContextVar("current_ws", default=None)

mcp = FastMCP(
    "PostDesk",
    instructions=(
        "PostDesk is a social media content calendar for one brand. You write the posts; PostDesk stores "
        "them, lets a human edit them, gets client approval through a link, and exports the calendar. "
        "Workflow: (1) call get_brand_and_status to see the brand voice and what already exists, "
        "(2) call set_brand if the user describes their brand, (3) write posts yourself and save them with "
        "add_posts (bulk, one call per batch), (4) call send_for_approval and give the user the review link, "
        "(5) later call get_client_feedback and revise rejected posts with update_post. "
        "Dates are YYYY-MM-DD, times are 24h HH:MM. Respect platform character limits (x=280, threads=500). "
        "Never invent that a post is published; only a human marks that in the app."
    ),
    stateless_http=True,
    json_response=True,
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)


def _ws_id() -> int:
    ws_id = current_ws.get()
    if not ws_id:
        raise ValueError("Not authenticated. Use the MCP URL shown on your PostDesk dashboard.")
    return ws_id


def _base_url() -> str:
    """Public URL of this deployment. Set BASE_URL, or the host sets RENDER_EXTERNAL_URL / RAILWAY_PUBLIC_DOMAIN."""
    env = os.environ.get("BASE_URL") or os.environ.get("RENDER_EXTERNAL_URL", "")
    if not env and os.environ.get("RAILWAY_PUBLIC_DOMAIN"):
        env = "https://" + os.environ["RAILWAY_PUBLIC_DOMAIN"]
    return env.rstrip("/")


@mcp.tool()
def get_brand_and_status() -> dict:
    """Start here. Returns the brand name, voice and audience saved for this workspace, how many posts
    exist in each status, and the client review link. Use the voice and audience when writing posts."""
    w = db.ws_by_id(_ws_id())
    return {
        "brand_name": w["brand_name"],
        "brand_voice": w["brand_voice"],
        "audience": w["audience"],
        "post_counts": db.summary(w["id"]),
        "client_review_link": f"{_base_url()}/review/{w['public_slug']}",
        "platforms_and_char_limits": db.PLATFORM_LIMITS,
    }


@mcp.tool()
def set_brand(brand_name: str = "", brand_voice: str = "", audience: str = "") -> dict:
    """Save the brand details so every future chat writes in the same voice.
    Only the fields you pass are changed. brand_voice example: 'Warm, playful, short sentences'."""
    return db.set_brand(
        _ws_id(),
        brand_name or None,
        brand_voice or None,
        audience or None,
    )


@mcp.tool()
def add_posts(posts: list[dict]) -> dict:
    """Save a batch of posts you wrote into the content calendar as drafts.

    Each post is an object with:
      platform (required): instagram | linkedin | x | facebook | threads | tiktok
      content (required): the final post text, already written, within the platform's character limit
      scheduled_date (required): YYYY-MM-DD
      scheduled_time (optional): HH:MM 24h, default 10:00
      hashtags (optional): list of strings or one space-separated string
      image_idea (optional): short description of the visual to shoot or design
    Valid posts are saved even if others fail; failures are listed in 'errors' so you can fix and resend them."""
    created, errors = db.add_posts(_ws_id(), posts)
    return {
        "created_count": len(created),
        "created": [
            {"id": p["id"], "platform": p["platform"], "date": p["scheduled_date"], "over_limit": p["over_limit"]}
            for p in created
        ],
        "errors": errors,
        "next_step": "Tell the user the posts are in their PostDesk dashboard as drafts. "
                     "Call send_for_approval when they want the client to review.",
    }


@mcp.tool()
def list_posts(status: str = "", month: str = "") -> dict:
    """List posts in the calendar, ordered by date. Optional filters:
    status = draft | pending_approval | approved | changes_requested | published
    month = YYYY-MM. Use this to avoid duplicating posts or to plan around what exists."""
    posts = db.list_posts(_ws_id(), status or None, month or None)
    return {
        "count": len(posts),
        "posts": [
            {k: p[k] for k in ("id", "platform", "scheduled_date", "scheduled_time", "status", "content",
                                "hashtags", "image_idea", "client_comment")}
            for p in posts
        ],
    }


@mcp.tool()
def update_post(
    post_id: int,
    content: str = "",
    platform: str = "",
    scheduled_date: str = "",
    scheduled_time: str = "",
    hashtags: str = "",
    image_idea: str = "",
) -> dict:
    """Edit an existing post. Only pass the fields you want to change. Editing a post that was approved or
    had client feedback moves it back to draft so it can be re-sent for approval."""
    fields = {
        "content": content, "platform": platform, "scheduled_date": scheduled_date,
        "scheduled_time": scheduled_time, "hashtags": hashtags, "image_idea": image_idea,
    }
    p = db.update_post(_ws_id(), post_id, {k: v for k, v in fields.items() if v})
    return {"id": p["id"], "status": p["status"], "content": p["content"], "scheduled_date": p["scheduled_date"]}


@mcp.tool()
def delete_post(post_id: int) -> dict:
    """Delete a post from the calendar. Only do this when the user clearly asks."""
    return {"deleted": db.delete_post(_ws_id(), post_id)}


@mcp.tool()
def send_for_approval(post_ids: list[int] | None = None) -> dict:
    """Send drafts to the client for approval. Pass post_ids to send specific posts (drafts and
    changes_requested only), or omit to send ALL drafts. Returns the public review link to share with
    the client. The client needs no login."""
    ws = db.ws_by_id(_ws_id())
    n = db.send_for_approval(ws["id"], post_ids or None)
    return {
        "sent_count": n,
        "client_review_link": f"{_base_url()}/review/{ws['public_slug']}",
        "tell_the_user": "Share this link with the client. They can approve each post or request changes.",
    }


@mcp.tool()
def get_client_feedback() -> dict:
    """Get posts where the client requested changes, with their comments. Revise each one with update_post,
    then call send_for_approval again. Also reports how many posts are approved."""
    ws_id = _ws_id()
    needs = db.list_posts(ws_id, status="changes_requested")
    return {
        "approved_count": len(db.list_posts(ws_id, status="approved")),
        "waiting_on_client": len(db.list_posts(ws_id, status="pending_approval")),
        "needs_changes": [
            {"id": p["id"], "platform": p["platform"], "content": p["content"], "client_comment": p["client_comment"]}
            for p in needs
        ],
    }


mcp_asgi = mcp.streamable_http_app()


# ----------------------------------------------------------------------------
# ASGI router: /mcp/<token> -> MCP server, scoped to that workspace. Everything else -> web app.
# ----------------------------------------------------------------------------
class MCPTokenRouter:
    def __init__(self, web_app):
        self.web_app = web_app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"].startswith("/mcp/"):
            parts = scope["path"].split("/")
            token = parts[2] if len(parts) > 2 else ""
            ws = db.ws_by_token(token) if token else None
            if not ws:
                resp = JSONResponse({"error": "Invalid MCP token. Copy the MCP URL from your dashboard."}, 401)
                await resp(scope, receive, send)
                return
            scope = dict(scope)
            scope["path"] = "/mcp"
            scope["raw_path"] = b"/mcp"
            marker = current_ws.set(ws["id"])
            try:
                await mcp_asgi(scope, receive, send)
            finally:
                current_ws.reset(marker)
        else:
            await self.web_app(scope, receive, send)


# ----------------------------------------------------------------------------
# Web app (what the human sees)
# ----------------------------------------------------------------------------
@asynccontextmanager
async def lifespan(app):
    db.init()
    async with mcp.session_manager.run():
        yield


web = FastAPI(title="PostDesk", lifespan=lifespan)


def session_ws(request: Request):
    cookie = request.cookies.get("pd_session")
    if not cookie:
        return None
    try:
        ws_id = signer.loads(cookie)
    except BadSignature:
        return None
    return db.ws_by_id(ws_id)


def base_url(request: Request) -> str:
    env = _base_url()
    if env:
        return env
    proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    return f"{proto}://{request.headers.get('host', request.url.netloc)}"


def login_redirect(ws_id) -> RedirectResponse:
    r = RedirectResponse("/dashboard", status_code=303)
    r.set_cookie("pd_session", signer.dumps(ws_id), httponly=True, samesite="lax", max_age=60 * 60 * 24 * 14)
    return r


@web.get("/health")
def health():
    return {"ok": True}


@web.get("/", response_class=HTMLResponse)
def home(request: Request):
    if session_ws(request):
        return RedirectResponse("/dashboard", status_code=303)
    return templates.TemplateResponse(request, "home.html", {})


@web.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    return templates.TemplateResponse(request, "auth.html", {"mode": "login", "error": None})


@web.post("/login")
def login(request: Request, username: str = Form(...), password: str = Form(...)):
    ws_id = db.verify_login(username, password)
    if not ws_id:
        return templates.TemplateResponse(
            request, "auth.html", {"mode": "login", "error": "Wrong username or password"}, status_code=401
        )
    return login_redirect(ws_id)


@web.get("/register", response_class=HTMLResponse)
def register_page(request: Request):
    return templates.TemplateResponse(request, "auth.html", {"mode": "register", "error": None})


@web.post("/register")
def register(request: Request, name: str = Form(...), username: str = Form(...), password: str = Form(...)):
    try:
        ws_id = db.create_workspace(name, username, password)
    except ValueError as e:
        return templates.TemplateResponse(
            request, "auth.html", {"mode": "register", "error": str(e)}, status_code=400
        )
    return login_redirect(ws_id)


@web.get("/logout")
def logout():
    r = RedirectResponse("/", status_code=303)
    r.delete_cookie("pd_session")
    return r


@web.get("/dashboard", response_class=HTMLResponse)
def dashboard(request: Request):
    ws = session_ws(request)
    if not ws:
        return RedirectResponse("/login", status_code=303)
    base = base_url(request)
    posts = db.list_posts(ws["id"])
    return templates.TemplateResponse(
        request,
        "dashboard.html",
        {
            "ws": ws,
            "posts": posts,
            "counts": db.summary(ws["id"]),
            "mcp_url": f"{base}/mcp/{ws['token']}",
            "review_url": f"{base}/review/{ws['public_slug']}",
            "limits": db.PLATFORM_LIMITS,
            "statuses": db.STATUSES,
        },
    )


def require_ws(request: Request):
    ws = session_ws(request)
    if not ws:
        raise PermissionError
    return ws


@web.exception_handler(PermissionError)
async def perm_handler(request, exc):
    return JSONResponse({"error": "Please log in again"}, status_code=401)


@web.post("/api/posts")
async def api_add(request: Request):
    ws = require_ws(request)
    body = await request.json()
    created, errors = db.add_posts(ws["id"], [body], created_by="human")
    if errors:
        return JSONResponse({"error": errors[0]["error"]}, status_code=400)
    return created[0]


@web.patch("/api/posts/{post_id}")
async def api_update(request: Request, post_id: int):
    ws = require_ws(request)
    body = await request.json()
    try:
        return db.update_post(ws["id"], post_id, body)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)


@web.delete("/api/posts/{post_id}")
def api_delete(request: Request, post_id: int):
    ws = require_ws(request)
    return {"deleted": db.delete_post(ws["id"], post_id)}


@web.post("/api/posts/{post_id}/status")
async def api_status(request: Request, post_id: int):
    ws = require_ws(request)
    body = await request.json()
    try:
        return db.set_status(ws["id"], post_id, body.get("status"))
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)


@web.post("/api/send-approval")
def api_send(request: Request):
    ws = require_ws(request)
    return {"sent": db.send_for_approval(ws["id"])}


@web.post("/api/brand")
async def api_brand(request: Request):
    ws = require_ws(request)
    b = await request.json()
    return db.set_brand(ws["id"], b.get("brand_name"), b.get("brand_voice"), b.get("audience"))


@web.get("/export.csv")
def export_csv(request: Request):
    ws = session_ws(request)
    if not ws:
        return RedirectResponse("/login", status_code=303)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(db.CSV_COLUMNS)
    w.writerows(db.export_rows(ws["id"]))
    return Response(
        buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="postdesk-calendar.csv"'},
    )


# ---- public client review page (no login) ----
@web.get("/review/{slug}", response_class=HTMLResponse)
def review_page(request: Request, slug: str):
    ws = db.ws_by_slug(slug)
    if not ws:
        return HTMLResponse("Review link not found", status_code=404)
    posts = [p for p in db.list_posts(ws["id"]) if p["status"] != "draft"]
    return templates.TemplateResponse(request, "review.html", {"ws": ws, "posts": posts, "slug": slug})


@web.post("/review/{slug}/decide")
def review_decide(
    slug: str,
    post_id: int = Form(0),
    decision: str = Form(...),
    comment: str = Form(""),
):
    ws = db.ws_by_slug(slug)
    if not ws:
        return HTMLResponse("Review link not found", status_code=404)
    if decision == "approve_all":
        db.approve_all_pending(ws["id"])
    else:
        db.client_decide(ws["id"], post_id, decision, comment)
    return RedirectResponse(f"/review/{slug}", status_code=303)


# The ASGI entry point
app = MCPTokenRouter(web)
