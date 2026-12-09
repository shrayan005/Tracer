# Tracer as an MCP server

Any MCP client (Claude Code, Claude Desktop, another agent) can use Tracer as its research backend: find papers,
follow the run, read the report, and ask questions answered with **quotes checked against the papers**.
Built 1 Dec 2026 with the official Python SDK (`mcp==2.3.0`, `MCPServer`). Code: `app/mcp_server.py`.

## Run it / connect it

The client starts the server itself, as a child process, and talks to it over stdin/stdout (the **stdio** transport).
From Claude Code on Windows (the server runs in WSL like the rest of Tracer):

```
claude mcp add tracer -- wsl -e bash -lc "cd /mnt/c/Users/Dell/Desktop/LLM/research_app && exec ~/.venvs/research_app/bin/python -m app.mcp_server"
```

Postgres and Redis must be running. `start_research` also needs the worker: `arq app.worker.WorkerSettings`.

## Over HTTP (3 Dec 2026)

The same tools at **`http://localhost:8010/mcp`**, served by the web server itself (`./start.sh` or
`uvicorn app.main:app --port 8010`).

| | stdio | HTTP |
|---|---|---|
| Who starts the server | the client, one process per chat | you, once (it is the web server) |
| Connection pool | one per process | one, shared with the web API |
| Who is asking | always the CLI's local user | the user who logged in through **OAuth** (below) |

Every request needs an OAuth access token: there are no pasted tokens (personal tokens were built and then removed
on 3 Dec 2026, so the browser login is the only way in).

- **Every request** is checked by the SDK's Bearer middleware (`TracerOAuthProvider.load_access_token`): missing,
  unknown, revoked or expired token, or a locked user → `401` before any tool runs.
- **Sessions belong to their token.** The token's client + user become the session's owner, so another token
  using a stolen `Mcp-Session-Id` gets `404`.
- **DNS rebinding:** only `Host: localhost` / `127.0.0.1` is accepted, so a web page can't reach the server
  through a domain that resolves to your machine.
- **Budget:** tools run as the token's user (`token_user_id`), so LLM calls count toward that user's daily budget.

Measured live (3 Dec 2026): connect 0.39 s (protocol 2026-07-28), `list_topics` 0.14 s (stdio: 3.3 s / 0.3 s,
because stdio starts a new Python process). It works from Windows with both the 2026-07-28 wire and the older
initialize handshake. `MCP_HTTP_ENABLED=false` removes the HTTP routes.

## OAuth login (3 Dec 2026)

With OAuth a client **gets its token by itself**: it sends you through a login + "Allow?" page in the browser.
Nothing to paste. `.mcp.json` only needs the URL:

```json
{ "mcpServers": { "tracer": { "type": "http", "url": "http://localhost:8010/mcp" } } }
```

Tracer is its own **authorization server**. The MCP SDK provides the protocol routes; `TracerOAuthProvider`
(`app/services/oauth_provider.py`) stores things and decides what's valid; `app/presentation/api/oauth_controller.py`
is the page.

```
① client  POST /mcp (no token)                       → 401  WWW-Authenticate: ... resource_metadata="…/.well-known/oauth-protected-resource/mcp"
② client  GET  /.well-known/oauth-protected-resource/mcp   → "my authorization server is http://localhost:8010"
③ client  GET  /.well-known/oauth-authorization-server     → where /authorize, /token, /register, /revoke are
④ client  POST /register  (name, redirect URI)       → a client id                 (oauth_clients; grants nothing)
⑤ browser GET  /authorize (+ PKCE hash, state)       → 302 /oauth/consent?request=…    (Redis, 10 min)
⑥ you     log in (same session as the web app), click Allow → 302 <redirect URI>?code=…&state=…&iss=…  (Redis, 5 min)
⑦ client  POST /token (code + PKCE secret)           → access token tro_… (1 h) + refresh token trr_… (30 d)
⑧ client  POST /mcp   Bearer tro_…                   → works; the tools act as YOU
⑨ client  POST /token (refresh)                      → a new pair; the old one stops
```

| Protection | How |
|---|---|
| Stolen code | **PKCE**: the code only works with the secret whose hash was sent in ⑤ (the SDK checks it) |
| Code used twice | deleted from Redis on use: a second use fails even in a race |
| Forged "Allow" (CSRF) | the form carries HMAC(session token, request id); the cookie is SameSite=Lax |
| Clickjacking | `frame-ancestors 'none'`, `X-Frame-Options: DENY` |
| Fake app names | the page says the name is chosen by the app, and shows where the browser goes next |
| Mix-up attack | the redirect carries `iss` (RFC 9207) |
| Stolen tokens | hashes only in the DB; access tokens live 1 hour |
| Copied refresh token | **rotation**: each refresh token works once; a used one seen again revokes the whole grant |
| Locked user | every token check joins `users.is_active` |

MCP Inspector: Transport **Streamable HTTP**, the URL above, then its OAuth button runs the same login.

Manage connected apps: in the web app, **Workspace menu → Connected apps** (list + Disconnect;
`GET/DELETE /api/connected-apps`), or `python -m app.cli oauth list`, `python -m app.cli oauth revoke <client id>`.
Tests: `tests/integration/test_mcp_oauth.py` runs the whole flow with the SDK's own OAuth client.

## Public HTTPS with ngrok (3 Dec 2026): claude.ai, ChatGPT

Browser chatbots connect from THEIR servers, so `localhost` is no good: they need a public https address.
ngrok gives one (free static dev domain) and forwards it to port 8010.

    ngrok http 8010                       # Windows; prints https://<name>.ngrok-free.dev
    # research_app/.env
    PUBLIC_BASE_URL=https://<name>.ngrok-free.dev
    ./start.sh                            # uvicorn runs with --proxy-headers (real visitor IPs)

Then add `https://<name>.ngrok-free.dev/mcp` as a custom connector (claude.ai: Settings → Connectors; ChatGPT:
developer mode). Its login opens Tracer's page in your browser (ngrok's free plan shows a "You are about to
visit" page first: click Visit).

What the internet can reach (`app/presentation/public_gate.py`, by the Host header):

| Through the public address | |
|---|---|
| `/mcp`, `/.well-known/oauth-*`, `/authorize`, `/token`, `/register`, `/revoke`, `/oauth/*` | on |
| everything else (`/api/...`, `/docs`, `/openapi.json`, files) | 404 |
| `POST /register` | at most 10 new apps per IP per hour |

From this machine (Host localhost / 127.0.0.1) everything works as before. uvicorn still listens on 127.0.0.1
only. The MCP host check also lets the public name in (`host_check` in `mcp_server.py`), and every token names
the public address as its issuer. So clients on this machine (Claude Code: `.mcp.json`) use the public URL too,
because a client refuses a server whose metadata names another address. When ngrok is off, they can't connect.
To go back to local only, remove `PUBLIC_BASE_URL` and set `.mcp.json` back to `http://localhost:8010/mcp`.

Risks that stay: the login page is on the internet (per-email + per-IP lockouts apply), and a connected app
spends your LLM budget. Disconnect apps you don't use.

## The tools

| Tool | What it does | Cost |
|---|---|---|
| `list_topics` | topics already researched (reuse before starting a new one) | none |
| `start_research(topic, papers)` | queues a research job, returns its id **at once** | 1-4 min, LLM tokens |
| `job_status(job_id, wait_seconds)` | status plus latest steps; waits up to 120 s, sending progress | none |
| `get_report(topic_id, max_chars)` | the Markdown report, cut at `max_chars` | none |
| `get_research_ideas(topic_id, max_chars)` | research ideas made in the Ideas tab, with their evidence and how-to guides | none |
| `ask(topic_id, question, detail)` | cited answer, each quote checked; `short` / `detailed` / `agent` | LLM tokens |
| `search_passages(query, topic_id?)` | word + meaning search over the passages | none (1 embedding) |

**The two token tools are off by default (9 Dec 2026).** `start_research` and `ask` are offered only with
`MCP_START_RESEARCH=true` / `MCP_ASK=true` in `research_app/.env`. Off, they are not registered at all, so the agent
never sees them, and the server instructions tell it to read the reports and passages instead. The reason: an agent
left to itself started research runs and spent the free-tier quota. Research is started in the web app; the agent
reads the results and answers from `search_passages` itself. The settings are read at startup: restart the API
(`make restart s=api`) and reconnect the client to see the change.

The report is also a **resource**: `tracer://topics/{id}/report`. The difference: a *tool* is something the agent
decides to call; a *resource* is data the user or client attaches as context.

## Design choices (tools are for an agent, not a person)

- **Few tools, each a whole step**, not one per API endpoint.
- **Plain text** with the ids the next call needs, plus a "Next: ..." hint. Long text is cut with a note, so it
  doesn't flood the agent's context.
- **Slow work never blocks a call for minutes:** `start_research` returns a job id, and `job_status` waits at most
  `wait_seconds`.
- **Errors written for the agent** ("you already have a research running") instead of stack traces.
- **Who is asking:** over stdio, the CLI's local user, so it has the same trust as `python -m app.cli`. LLM calls
  count toward that user's daily budget.
- **stdout is the protocol:** logs go to stderr, and there is never a `print()` in the server.

## Measured (live, 1 Dec 2026, topic 9196)

Connect 3.3 s · `list_topics` 0.3 s · `get_report` 0.1 s · `search_passages` 0.7 s · `ask` 2.5 s
(4 sentences, 4 checked quotes).

## Not yet

- ~~Expired token rows are never deleted yet.~~ Update 2026-12-05: done. The worker's housekeeping deletes them
  (`delete_expired_tokens`), and `python -m app.cli oauth cleanup` does it on demand.
- Per-app permissions (read-only vs. may start research): every app gets the one `tracer` scope.
