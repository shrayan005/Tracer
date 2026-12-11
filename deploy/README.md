# Deploy Tracer to a VM

Puts the whole stack online at **https://trace.devfagoon.online**:

| URL | goes to |
|---|---|
| `https://trace.devfagoon.online/` | web app (container `web`, `127.0.0.1:3015`) |
| `https://trace.devfagoon.online/docs` | backend API docs (container `api`, `127.0.0.1:8010`) |
| `/api/...`, `/openapi.json`, `/redoc` | backend |
| `/mcp` and the OAuth paths | backend (MCP connectors for claude.ai / ChatGPT) |

```
internet ──443──> nginx on the VM (TLS from Let's Encrypt)
                    ├─ /docs, /api/, /mcp, OAuth ──> 127.0.0.1:8010  api
                    └─ everything else ───────────> 127.0.0.1:3015  web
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
  ufw is on). Keep 8010 and 3015 closed: they only need to answer on 127.0.0.1.

## Steps on the VM

```bash
git clone <your repo> LLM && cd LLM

# 1. secrets (both files are git-ignored)
cp research_app/.env.example research_app/.env     # then fill in the API keys (Gemini, Groq, OpenRouter, ...)
cp deploy/compose.env.example .env                 # then set a long random POSTGRES_PASSWORD

# 2. nginx + HTTPS certificate
make nginx EMAIL=you@example.com

# 3. build and start everything; it waits until the API answers
make up
```

The first start takes a while: the images build, then the `migrate` container creates the schema and downloads
the local models into `research_app/data/models`. Follow it in another terminal with `make logs`.
The root `Makefile` wraps everything (`make` lists the commands); `deploy/up.sh` still works the same way.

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
- Make an admin account for the admin panel (`/admin/login`: users, jobs, costs, unblock). It is separate from your
  research account: `bash deploy/up.sh exec api python -m app.cli admin create you@example.com` (it asks for a
  password; run it after `make update`, whose migrations add `admin_accounts`).
- `DAILY_TOKEN_BUDGET` and `GLOBAL_DAILY_TOKEN_BUDGET` limit how much of the shared free-tier API keys users can spend.
- With `STORAGE_BACKEND=s3`: `PDF_DIRECT_LINK_SECONDS=300` lets browsers load PDFs straight from the bucket (signed
  links valid 5 minutes) instead of through the API. The bucket must allow the site's origin. `storage cors --set`
  REPLACES the rule, so list every origin that uses the bucket (local dev, local Docker, this site):
  `python -m app.cli storage cors --set --origin https://trace.devfagoon.online --origin http://localhost:8080`
  (WEB_BASE_URL is added by itself). `storage cors` alone shows the current rule.

## Google login (optional)

In the Google Cloud console, add this authorized redirect URI to the OAuth client:
`https://trace.devfagoon.online/api/auth/google/callback`. Then set `GOOGLE_CLIENT_ID` and
`GOOGLE_CLIENT_SECRET` in `research_app/.env`.

## Email: login codes and password reset (optional)

With email set up, a password login and a sign-up both ask for a 6-digit code sent to the address, and the login
page shows "Forgot password?". Google login skips the code: Google has checked the address already.
Without `SMTP_HOST` none of this runs and logins need the password only.

For Gmail:
1. On the Google account that sends the mail, turn on 2-Step Verification.
2. Open https://myaccount.google.com/apppasswords, make an app password called "Tracer", and copy the 16 letters.
3. Add to `research_app/.env` on the VM:
   ```
   SMTP_HOST=smtp.gmail.com
   SMTP_PORT=587
   SMTP_USERNAME=you@gmail.com
   SMTP_PASSWORD=the16letterapppassword
   SMTP_FROM=Tracer <you@gmail.com>
   ```
4. `make restart s=api`, then log out and in again: the code should arrive within a minute.
   If nothing arrives, `make logs s=api` shows the SMTP error. Gmail allows about 500 emails a day.

The reset link points at `WEB_BASE_URL` (`https://trace.devfagoon.online/reset-password?token=...`), works once,
for 30 minutes. Setting a new password logs every device out. The other limits are in `research_app/.env.example`.

## Rate limits

Two layers:
- **nginx** (`nginx/trace.devfagoon.online.conf`), per client IP: login, sign-up, codes, password reset and the
  OAuth login 10 requests a minute (bursts of 10); every other backend request 20 a second (bursts of 60).
  Over the limit nginx answers 429 without touching the app.
- **The app**: failed logins lock the email (30 s, 60 s, ... up to 15 min) and the IP; sign-ups, reset links and
  MCP client registrations per IP per hour; 5 tries and 5 sends per code; LLM tokens per user per day
  (`DAILY_TOKEN_BUDGET`) and for everyone (`GLOBAL_DAILY_TOKEN_BUDGET`), and dollars per paid provider
  (`LLM_DAILY_USD_BUDGETS`), checked before every LLM call; 2 uploads being read at once and 50 in all per user.
  Outgoing calls (LLM providers, embeddings, every paper source) wait for the app's own rate limits, one token
  bucket per name shared by every process through Redis (`DEFAULT_RATE_LIMITS` in config.py; `cli llm status`
  shows them and today's budgets).

After the nginx file changes (a `git pull`), install it again with `make nginx EMAIL=you@example.com`. The
certificate exists, so the script only copies the file to `/etc/nginx/sites-available/trace.devfagoon.online.conf`,
runs `nginx -t` and reloads.

## MCP connector

In claude.ai or ChatGPT, add a custom connector with the URL `https://trace.devfagoon.online/mcp`. It logs in
through the app's OAuth pages. No ngrok is needed any more.

## Everyday commands

```bash
make update               # git pull, rebuild changed images, run new migrations, restart
make ps                   # what is running
make logs s=api           # follow logs (all services without s=)
make restart s=worker     # restart one service
make stop / make start    # pause and resume; make down removes the containers (data is kept)
make health               # check the live site
make cli args="llm status"            # the app's CLI, e.g. free-tier limits
make user EMAIL=someone@example.com   # create a login
make backup               # database dump to research_app/data/backups/
make cert-test            # check certificate renewal (it runs by itself)
```
Not in the docker group? Add `DOCKER="sudo docker"`, e.g. `make DOCKER="sudo docker" up`.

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
