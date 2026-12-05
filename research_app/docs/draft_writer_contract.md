# Draft writer: shared contract

The draft writer turns ONE topic's papers (a finished research run, prepared for questions) into a written
draft such as a literature review, an explainer article, a research proposal or a policy brief. Every
factual sentence cites a passage, and code checks its quote and numbers, as in Ask. There is no "tips" step.

> Update 2026-12-05: this is the v1 contract. Since then: v2 (`docs/draft_writer_v2_plan.md`) added
> `POST /api/drafts/{id}/sections/{key}/revise` and the status "revising"; brief length "full" writes a full
> paper (`app/services/draft_longform.py`). The draft schemas now live in `app/domain/drafts.py` (still
> re-exported from `app/domain/schemas.py`).

## Flow
```
POST /api/topics/{topic_id}/drafts {brief}      -> DraftInfo(status "outlining") + a job (kind "draft", stage "outline")
  job: perspectives (deep) -> outline pass 1 (template) -> pass 2 (LLM)  -> status "outline_ready"
PUT  /api/drafts/{id}/outline {DraftOutline}    -> user edits (only while "outline_ready")
POST /api/drafts/{id}/write                     -> status "writing" + a job (kind "draft", stage "write")
  job: evidence packs -> section writers -> checks -> rewrite -> polish -> references/stats -> status "done"
any failure                                     -> status "failed", error set (retry = POST outline/write again)
```

## Already written (do not redesign)
- Schemas: `app/domain/schemas.py`, section "Draft writer" (DraftBrief, PerspectiveQuestion, OutlineSection,
  DraftOutline, DraftPart, DraftSection, DraftStats, DraftInfo, DraftSummary). `JobKind` includes "draft".
- Table: `Draft` in `app/repositories/models.py` (`drafts`), migration `alembic/versions/dbbe6479d1b1_drafts.py`.
- Repository: `app/repositories/draft_repository.py`.
- Pipeline stub: `app/services/draft_pipeline.py` (class `DraftPipeline`, `build_outline`, `write`).

## Ownership (each agent only edits its own files)
| Part | Files |
|---|---|
| Pipeline (AI) | `app/services/draft_pipeline.py`, `app/services/draft_templates.py`, `app/services/reference_styles.py` (APA/MLA/Harvard), `tests/unit/test_reference_styles.py`, `tests/unit/test_draft_pipeline.py`, `tests/unit/test_draft_templates.py`, and an LLM route for purpose "draft" in `config.py` |
| Backend plumbing | alembic migration, `app/services/draft_service.py`, `app/presentation/draft_export.py`, `app/presentation/api/drafts_controller.py`, `app/main.py` (router), `app/dependencies.py`, `app/services/job_service.py`, `app/worker.py`, requirements (python-docx), tests for these, `research_web/openapi.json` + `src/api/schema.d.ts` regen |
| Web UI | `research_web/src/**` except the generated `schema.d.ts` (the plumbing agent regenerates it) |

## API (the plumbing agent builds it; the UI uses it)
All endpoints need login (cookie) and return 404 for another user's draft or topic.
| Method & path | Body | Returns | Errors |
|---|---|---|---|
| GET `/api/topics/{topic_id}/drafts` | | `DraftSummary[]` newest first | 404 |
| POST `/api/topics/{topic_id}/drafts` | `DraftBrief` | `DraftInfo` (202) with `job_id` | 404; 409 no results or not prepared for questions; 409 a draft of this topic is already outlining/writing; 429 budget |
| GET `/api/drafts/{id}` | | `DraftInfo` | 404 |
| PUT `/api/drafts/{id}/outline` | `DraftOutline` | `DraftInfo` | 409 unless status is outline_ready |
| POST `/api/drafts/{id}/write` | | `DraftInfo` (202) with `job_id` | 409 unless outline_ready (or failed with an outline); 429 |
| POST `/api/drafts/{id}/outline` | | `DraftInfo` (202): rebuild the outline | 409 while outlining/writing; 429 |
| DELETE `/api/drafts/{id}` | | 204 | 409 while outlining/writing |
| GET `/api/drafts/{id}/export.md` | | Markdown file (attachment) | 409 unless done |
| GET `/api/drafts/{id}/export.docx` | | Word file (attachment) | 409 unless done |

Progress: the job's normal progress messages (`GET /api/jobs/{job_id}/events` SSE, or `useJob(job_id)`
in the web app). When the job finishes, GET the draft again.

Job params: `{"draft_id": int, "topic_id": int, "stage": "outline" | "write"}`. The job's topic_id is set
when done. Draft jobs never run the "prepare for questions" step.

## Rendering rules (UI and export)
- A claim with a citation shows a marker such as `(Brose et al., 2003)` (or a number) that opens the passage
  with the quote highlighted, using the same Citation type as Ask.
- A part with flags is shown with a ⚠ marker and its flags. It is never hidden.
- A transition has no citation.
- `lead` is shown first as a summary paragraph, then each section (`heading`, then its parts as a paragraph).
- `references` is a ready-formatted list in the brief's citation style.
- Always show a "Draft: check before you use it" note.
