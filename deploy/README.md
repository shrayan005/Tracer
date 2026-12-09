# Deploy Tracer to a VM

Puts the whole stack online at **https://trace.devfagoon.online**:

| URL | goes to |
|---|---|
| `https://trace.devfagoon.online/` | web app (container `web`, `127.0.0.1:8080`) |
| `https://trace.devfagoon.online/docs` | backend API docs (container `api`, `127.0.0.1:8010`) |
| `/api/...`, `/openapi.json`, `/redoc` | backend |
| `/mcp` and the OAuth paths | backend (MCP connectors for claude.ai / ChatGPT) |

```
internet ──443──> nginx on the VM (TLS from Let's Encrypt)
                    ├─ /docs, /api/, /mcp, OAuth ──> 127.0.0.1:8010  api
                    └─ everything else ───────────> 127.0.0.1:8080  web
                                     db, redis, worker, uploads: inside Docker only, no ports
```

Both Docker ports listen on `127.0.0.1` only, so the VM's nginx is the only way in.

## Files

| file | what it does |
|---|---|
| `nginx/trace.devfagoon.online.conf` | the nginx site (HTTP; certbot adds HTTPS to the installed copy) |
| `nginx-setup.sh` | installs nginx + certbot if missing, installs the site, gets the certificate |
| `docker-compose.prod.yml` | production settings on top of the root `docker-compose.yml` |
| `compose.env.example` | template for the root `.env` (the database password) |
| `up.sh` | checks the env files, then runs docker compose with both files |

## Before you start (once)

- An Ubuntu or Debian VM with **Docker** and the compose plugin (`docker compose version` works).
  About 4 GB RAM is enough: the embedding model and the reranker run on the CPU.
- A DNS **A record**: `trace.devfagoon.online` -> the VM's public IP. Check it with `dig +short trace.devfagoon.online`.
- Ports **80 and 443** open, in the cloud provider's firewall and on the VM (`sudo ufw allow 'Nginx Full'` if
  ufw is on). Keep 8010 and 8080 closed: they only need to answer on 127.0.0.1.

## Steps on the VM

```bash
git clone <your repo> LLM && cd LLM

# 1. secrets (both files are git-ignored)
cp research_app/.env.example research_app/.env     # then fill in the API keys (Gemini, Groq, OpenRouter, ...)
cp deploy/compose.env.example .env                 # then set a long random POSTGRES_PASSWORD

# 2. nginx + HTTPS certificate
sudo bash deploy/nginx-setup.sh you@example.com

# 3. build and start everything
bash deploy/up.sh
```

The first start takes a while: the images build, then the `migrate` container creates the schema and downloads
the local models into `research_app/data/models`. Follow it with `bash deploy/up.sh logs -f migrate api`.

Then open https://trace.devfagoon.online, sign up, and check https://trace.devfagoon.online/docs.

## What the production settings change

`docker-compose.prod.yml` sets these for the backend containers. They override `research_app/.env`:

| setting | value | why |
|---|---|---|
| `PUBLIC_HOSTS` | `["trace.devfagoon.online"]` | Without it, the backend's public gate (`app/presentation/public_gate.py`) answers only MCP + OAuth for any host other than localhost, and every page returns 404. The web API still needs a login. |
| `WEB_BASE_URL` | `https://trace.devfagoon.online` | where "Log in with Google" returns |
| `PUBLIC_BASE_URL` | `https://trace.devfagoon.online` | the OAuth issuer; MCP is at `/mcp` under it |
| `COOKIE_SECURE` | `true` | the login cookie is sent over HTTPS only |

Also worth setting in `research_app/.env` for a public server:
- `REGISTRATION_OPEN=false` stops anyone on the internet creating accounts. You then add users with
  `bash deploy/up.sh exec api python -m app.cli users add ...`.
- `DAILY_TOKEN_BUDGET` and `GLOBAL_DAILY_TOKEN_BUDGET` limit how much of the shared free-tier API keys users can spend.

## Google login (optional)

In the Google Cloud console, add this authorized redirect URI to the OAuth client:
`https://trace.devfagoon.online/api/auth/google/callback`. Then set `GOOGLE_CLIENT_ID` and
`GOOGLE_CLIENT_SECRET` in `research_app/.env`.

## MCP connector

In claude.ai or ChatGPT, add a custom connector with the URL `https://trace.devfagoon.online/mcp`. It logs in
through the app's OAuth pages. No ngrok is needed any more.

## Everyday commands

```bash
git pull && bash deploy/up.sh          # update: rebuild changed images, run new migrations, restart
bash deploy/up.sh ps                   # what is running
bash deploy/up.sh logs -f api worker   # logs
bash deploy/up.sh down                 # stop (data is kept in the pgdata volume and research_app/data)
bash deploy/up.sh exec api python -m app.cli llm status   # free-tier limits
sudo certbot renew --dry-run           # check certificate renewal (it runs by itself)
```

## Troubleshooting

- **502 Bad Gateway**: the containers aren't up yet or `api` is unhealthy. Run `bash deploy/up.sh ps` and
  `logs api`.
- **"Not found" on every page**: the request reached the backend under a name that isn't in `PUBLIC_HOSTS`.
  Check the domain in `docker-compose.prod.yml`.
- **Logged in, but immediately logged out**: you opened the site over `http://`. The cookie is HTTPS-only
  (`COOKIE_SECURE`), and certbot's redirect should send you to https.
- **Uploads or model downloads fail with permission errors**: `sudo chown -R 1000:1000 research_app/data`
  (the containers run as uid 1000).
- **Certificate request fails**: DNS doesn't point at the VM yet, or port 80 is closed.
