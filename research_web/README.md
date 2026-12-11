# research_web

The web app for the research assistant: a plain, fast React UI on top of the API in `../research_app`.

What it does: a landing page at `/`, the app itself under `/app` · log in · **New research** (live steps while it
runs) · **Library** of topics · a topic opens as a tab with **Papers** (sortable table, paper details in the right
panel), **Map** (how the papers relate: agree, disagree, cite), **Connections**, **Gaps**, **Overview**
(+ Markdown download), **Ask** (questions answered only from the topic's papers, streamed live; citation chips
open the PDF at the quoted passage, evidence quotes underneath, ⚠ where a check failed), **Ideas** (new studies
the papers point to, with a how-to guide; Markdown download), **Write** (grounded drafts: outline, edit,
revise a section, .md/.docx) and **Your PDFs** (add your own PDFs) · **Chats** (saved per topic) · **Search**
(passages across all your papers, no LLM) · **Runs** (background jobs with a timeline of where the time went,
retry when failed) · **Usage** and AI provider status (sidebar, shown while a provider is out of quota) ·
**Connected apps** (Workspace menu: MCP clients that logged in through OAuth, disconnect).

**Admin panel** (`/admin`, its own login at `/admin/login`, in the research app's frame: `layout/AdminLayout.tsx`
and `pages/admin/`): dashboard (providers, budgets, 14-day usage chart, failures, activity), users (search, lock/unlock,
sign out everywhere, connected apps), every job (filter, retry, timeline), AI & spend, the admin log. Admin accounts
are separate from research accounts and made on the server: `python -m app.cli admin create <email>`.

## Run it

Easiest: `../start.sh` (WSL) or `../start-tracer.bat` (Windows) starts the API, both workers and this app
in one terminal. By hand (WSL, three SEPARATE terminals: each command keeps running):

```bash
# terminal 1: the API
cd /mnt/c/Users/Dell/Desktop/LLM/research_app && source ~/.venvs/research_app/bin/activate
uvicorn app.main:app --port 8010 --proxy-headers --forwarded-allow-ips 127.0.0.1   # real client IPs behind a proxy (../research_app/README.md)

# terminal 2: the workers (main queue: research, analyze, prepare, draft; uploads queue: PDFs + OCR)
cd /mnt/c/Users/Dell/Desktop/LLM/research_app && source ~/.venvs/research_app/bin/activate
arq app.worker.WorkerSettings & arq app.worker.UploadWorkerSettings

# terminal 3: the web app -> http://localhost:5173
cd /mnt/c/Users/Dell/Desktop/LLM/research_web
npm run dev                  # (the first time: npm install)   the app itself is at /app
```

Stop any of them with Ctrl+C.

The dev server forwards `/api` to the API on port 8010, so the browser sees one origin: the login cookie
works without any CORS setup. In Docker (`Dockerfile`), nginx serves the built app and does the same
forwarding (`nginx.conf`, with buffering off so the streamed answers and job progress arrive live).

First time: give your CLI user a password so you can log in and see the topics you made with the CLI:

```bash
cd ../research_app && python -m app.cli users set-password local@localhost
```

## Commands

| Command | What |
|---|---|
| `npm run dev` | dev server with live reload |
| `npm run build` | type-check + production build into `dist/` |
| `npm run preview` | serve the production build from `dist/` |
| `npm run typecheck` | type-check only |
| `npm run lint` | ESLint (TypeScript rules + React's rules of hooks) |
| `npm test` | unit tests of the helpers + a few component tests in jsdom (Vitest, ~40 s in WSL, no browser) |
| `npm run gen:api` | regenerate `src/api/schema.d.ts` from `openapi.json` |

`node_modules` is installed from WSL (Linux builds of esbuild/rollup), so run these in WSL, not in Windows.

When the backend's API changes, refresh `openapi.json` and the types:

```bash
cd ../research_app && python -c "import json; from app.main import app; print(json.dumps(app.openapi(), indent=1))" > ../research_web/openapi.json
cd ../research_web && npm run gen:api && npm run typecheck    # shows every place the UI must follow
```

## Layout

```
src/
  api/          client.ts (fetch + errors + postStream for SSE) · queries.ts (TanStack Query hooks) · types.ts and
                draftTypes.ts (friendly names) · documents.ts (PDF viewer) · schema.d.ts (generated)
  layout/       AppLayout (3 panes + login guard) · Sidebar (Topics, Chats, Runs, Usage) · PageHeader · ErrorBoundary
  pages/        Landing · Login · Library · Topic (9 views in groups, paper panel) · NewResearch · Search ·
                ConnectedApps · NotFound
  components/   TopicTabs · PaperTable · PaperPanel · ReportViews · PaperMap · IdeasView · UploadsView · Composer ·
                JobSteps · JobTimeline · TrustDots · CopyButton ... and per view: ask/ · write/ · map/ · pdf/
  lib/          plain helpers, each with its .test.ts: format · sse (reads a streamed answer) · progress · timeline ·
                paperMap · pdfGeometry · llmStatus · ... · openTopics.ts: open tabs, remembered
  styles/       app.css (CSS variables, no UI kit) + one sheet per big view (ask, write, map, ideas, progress,
                landing), imported by that view
```

Choices: Vite + React + TypeScript, TanStack Query (cache, prefetch on hover, polling only while a job
runs), React Router, plain CSS, lucide icons, Inter + Source Serif 4 (self-hosted, @fontsource). No UI
framework: the app is ~140 KB gzipped; the PDF viewer (pdf.js, ~135 KB) loads only when a PDF opens.
