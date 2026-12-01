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

## The tools

| Tool | What it does | Cost |
|---|---|---|
| `list_topics` | topics already researched (reuse before starting a new one) | none |
| `start_research(topic, papers)` | queues a research job, returns its id **at once** | 1-4 min, LLM tokens |
| `job_status(job_id, wait_seconds)` | status plus latest steps; waits up to 120 s, sending progress | none |
| `get_report(topic_id, max_chars)` | the Markdown report, cut at `max_chars` | none |
| `ask(topic_id, question, detail)` | cited answer, each quote checked; `short` / `detailed` / `agent` | LLM tokens |
| `search_passages(query, topic_id?)` | word + meaning search over the passages | none (1 embedding) |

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

The **streamable HTTP** transport, so remote clients can connect. It needs a login: a per-user token, never the
local user.
