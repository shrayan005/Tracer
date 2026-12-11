# PDF highlight: API contract

"Click a citation, see the highlighted passage in the real PDF." Backend contract for the viewer.

## Changes and clarifications to the original contract

- **Clarified (shape unchanged): `matches` lists the pages of the ONE best placement of the quote**, in reading
  order. A quote that runs over a page break gives two entries (page N, page N+1) with the same score; a quote
  that runs over lines or columns gives several rects in one entry. Alternative placements (the same words
  elsewhere in the paper) are not returned, so the viewer can highlight every entry and scroll to `matches[0]`.
- **Added (no change needed in the viewer): `document_id` and `pdf` are also on every `ReportPaper`** (the papers
  of `GET /api/topics/{topic_id}`), so the PaperPanel can show "View PDF" with no extra request. The endpoint of
  point 4 exists as well, for a paper you only have the id of.
- **Clarified: `document_id` may be set while `pdf` is false**: the paper's full text came from JATS/PMC XML
  (there is no PDF to show). Only call the PDF routes when `pdf` is true.
- Citations saved before this feature (old chats, older drafts) are filled in when they are read
  (`GET /api/chats/{id}`, `GET /api/drafts/{id}`), so old answers can open the PDF too.

## 1. Citation

```ts
Citation {
  ...existing fields (paper_id, rank, uploaded, filename, label, section, quote, chunk_id, passage)
  document_id: number | null   // the paper's stored document this user may open; null = none
  pdf: boolean                 // true only if that document is a PDF this user may open
}
```

Filled wherever citations are built: Ask (Short / Detailed, streamed `sentence` events and the final `done`),
the research agent (Ask -> Agent) and drafts (lead + sections + perspective answers).

Also on `ReportPaper` (topic report): `document_id: number | null`, `pdf: boolean`, same meaning.

## 2. `GET /api/documents/{document_id}/pdf`

The PDF bytes.

- Access: the logged-in user is linked to the document through an upload (`user_documents`), OR owns a topic
  that contains the paper this document belongs to. Anything else, a missing id, or a document that is not a
  PDF: **404** (never 403, so ids don't leak). Not logged in: 401.
- Response headers:
  - `Content-Type: application/pdf`
  - `Content-Disposition: inline; filename="<safe ascii name>.pdf"; filename*=UTF-8''<encoded>`
    (an upload: the name it was uploaded with; otherwise `paper-<paper_id>.pdf`)
  - `X-Content-Type-Options: nosniff`
  - `Cache-Control: private, max-age=3600`
  - `ETag: "<sha256>"`; a request with `If-None-Match` equal to it gets **304** with no body
  - `Accept-Ranges: bytes`
- Range requests: one range (`Range: bytes=0-65535`, `bytes=1000-`, `bytes=-500`) gets **206** with
  `Content-Range: bytes a-b/size`; an unsatisfiable range gets **416** with `Content-Range: bytes */size`.
  Several ranges in one request, or an `If-Range` that doesn't match the ETag: the whole file (200).
- The file is read ONLY from the key built from the document's stored sha256; nothing from the request
  ever becomes a path.
- Order: access check, then 304 (no file read at all), then a direct link, then the bytes.
- `?download=1`: `Content-Disposition: attachment; ...` (the Download button). After a redirect to another
  origin the browser ignores `<a download>`, so the header is what makes it save the file.
- Direct links (`STORAGE_BACKEND=s3` and `PDF_DIRECT_LINK_SECONDS` > 0): after the access check the answer is
  **307** to a presigned bucket GET valid that many seconds, with `Cache-Control: private, no-store` and
  `Referrer-Policy: no-referrer`. The bucket then answers the browser itself, ranges included; the link carries
  our `Content-Type` and `Content-Disposition` as `response-*` overrides. Anyone holding a link can fetch that
  file until it expires. The bucket needs a CORS rule for the site's origin (`python -m app.cli storage cors
  --set`). If signing fails, the API serves the bytes as above.

## 3. `POST /api/documents/{document_id}/locate`

Body:

```json
{ "quote": "string (1-2000 chars)", "passage": "string (optional, up to 20000 chars)" }
```

Same access rule as above (404 otherwise; also 404 for a non-PDF document). 422 for an empty quote.

Response 200:

```ts
{
  page_count: number,
  method: "exact" | "fuzzy" | "passage" | "none",
  matches: [
    { page: number,                       // 1-based
      rects: [[x0, y0, x1, y1], ...],     // normalised 0..1 of page width/height, origin top-left, one per line
      score: number }                     // 1.0 exact; fuzzy/passage: word similarity 0..1
  ]
}
```

- `exact`: every word of the quote found in order (spaces, line breaks, hyphenation at line ends, ligatures,
  curly quotes and punctuation are ignored; when the words don't line up as they are, page furniture between
  them is skipped and the quote tried again: running heads and footers, page and line numbers, a sideways
  "Downloaded from ..." note, typically over a page break; the furniture is never highlighted). `fuzzy`: found word by word with a few words differing
  (a garbled or OCR-misread word), score >= 0.85. `passage`: the quote could not be placed, so the whole
  passage (`passage` from the citation) is highlighted instead. `none`: neither could be placed; `matches` is
  empty (the viewer can still open page 1).
- A quote trimmed with an ellipsis ("a ... b", "a … b", "a [...] b") is placed piece by piece; all pieces'
  rects are returned (the skipped words are not highlighted).
- Coordinates are of the page as displayed (page rotation applied), relative to the page's visible box.
- Results are cached (Redis, 30 days) by (file sha256, quote + passage hash, locator version).
- A PDF that takes too long to read (> 30 s) gives method `none` rather than an error.

## 4. `GET /api/papers/{paper_id}/document?topic_id=`

`{ "document_id": number | null, "pdf": boolean }` for a paper of one of the user's topics (or one of the user's
own uploads). `topic_id` is optional; when given, the paper must be in that topic. 404 if the paper isn't in
any topic of the user's. Prefer `ReportPaper.document_id` / `.pdf` when the report is already loaded.
