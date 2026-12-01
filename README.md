# PostDesk

A social media content calendar that runs on the customer's own Claude plan.
**There is no AI inside this app.** No AI keys, no AI SDKs. Claude writes the posts and sends them in through MCP. PostDesk stores them, lets a human edit, gets client approval through a public link, and exports the calendar.

```
Claude (customer's plan) --MCP--> PostDesk (stays live) --> human edits --> client approves --> CSV export
```

## Try it (judges)

| | |
|---|---|
| Live app | `https://YOUR-APP.onrender.com` |
| Test login | username `demo`, password `demo1234` |
| MCP link | `https://YOUR-APP.onrender.com/mcp/demo-postdesk-token` |
| Client review link (no login) | `https://YOUR-APP.onrender.com/review/demo-review` |

### Connect to Claude (about 1 minute)
1. Open Claude, then **Settings > Connectors > Add custom connector**.
2. Name: `PostDesk`. Paste the MCP link above. Save.
3. Start a new chat and enable the PostDesk connector.
4. Paste this request:

> Using PostDesk, read my brand details, then plan 7 days of posts for Instagram, LinkedIn and X. Save them as drafts, then send them for approval and give me the client review link.

5. Open the live app, log in, and see the posts. Edit one, then open the review link, request changes on a post, and ask Claude: *"Check PostDesk for client feedback and fix those posts."*

Anyone can also click **Sign up** in the app to get their own workspace and their own private MCP link (shown on the dashboard).

## MCP tools

| Tool | What it does |
|---|---|
| `get_brand_and_status` | Brand voice, audience, post counts, review link |
| `set_brand` | Save brand voice so every chat sounds the same |
| `add_posts` | Save a batch of posts as drafts (validates platform, date, time) |
| `list_posts` | See what exists, filter by status or month |
| `update_post` | Edit a post (revise after feedback) |
| `delete_post` | Remove a post |
| `send_for_approval` | Send drafts to the client, returns the review link |
| `get_client_feedback` | Posts where the client asked for changes, with comments |

Auth: the secret token in the MCP URL maps to one workspace. Each workspace only ever sees its own posts.

## Run locally

```bash
pip install -r requirements.txt
uvicorn app:app --port 8000
# open http://localhost:8000  (demo / demo1234)
# MCP: http://localhost:8000/mcp/demo-postdesk-token
```

## Deploy on Render (free)

1. Push this folder to a GitHub repo.
2. Render > New > Blueprint > pick the repo. `render.yaml` does the rest.
3. Wait for the deploy, then open the URL. The dashboard shows the exact MCP link.

Environment variables: `SECRET_KEY` (auto-generated), `DEMO_TOKEN` (demo workspace token), `BASE_URL` (optional, auto-detected on Render and Railway), `DB_PATH` (SQLite file location).

Note: Render's free tier has no persistent disk, so SQLite resets on redeploy. The demo workspace re-seeds itself on every start. For real customers, attach a disk and set `DB_PATH=/data/postdesk.db`, or move to Postgres.

## Stack
FastAPI, official MCP Python SDK (streamable HTTP), SQLite, Jinja templates. Hosting is the only cost.
