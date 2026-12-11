"""
The PDF viewer's routes (click a citation, see the passage highlighted in the real PDF). Contract:
docs/pdf_highlight_contract.md.

    GET  /api/documents/{id}/pdf           the PDF itself (ETag/304, one byte range for pdf.js), or a 307 to a
                                           short-lived signed bucket link (PDF_DIRECT_LINK_SECONDS > 0, S3 storage)
    POST /api/documents/{id}/locate        where a quote sits on its pages
    GET  /api/papers/{id}/document         a paper's stored file, as far as you may open it

A document you may not open looks exactly like a missing one: 404, never 403 (ids don't leak).
"""

import re
import unicodedata
from urllib.parse import quote as url_quote

from fastapi import APIRouter, Depends, Path, Query, Request, Response, status

from app.dependencies import get_pdf_view_service, require_user_id
from app.domain.schemas import LocateRequest, PaperDocument, PdfLocation
from app.services.pdf_view_service import PdfViewService

router = APIRouter(prefix="/api", tags=["documents"])

MAX_ID = 2**31 - 1                        # ids are Postgres integers: a bigger number is a 422, not a 500
PDF_RESPONSES = {
    200: {"content": {"application/pdf": {"schema": {"type": "string", "format": "binary"}}},
          "description": "the PDF"},
    206: {"description": "one byte range of the PDF (Range: bytes=...)"},
    304: {"description": "not modified (If-None-Match matched the ETag)"},
    307: {"description": "fetch it from Location: a short-lived signed link to the file in the bucket"},
    404: {"description": "no such document, not a PDF, or not yours to open"},
    416: {"description": "the requested range is outside the file"},
}


@router.get("/documents/{document_id}/pdf", response_class=Response, responses=PDF_RESPONSES)
async def get_pdf(request: Request, document_id: int = Path(ge=1, le=MAX_ID),
                  download: bool = Query(False, description="save it as a file instead of showing it"),
                  viewer: PdfViewService = Depends(get_pdf_view_service),
                  user_id: int = Depends(require_user_id)) -> Response:
    """Access is checked first; the file itself is touched only when needed, cheapest answer first:
    304 (the browser has these bytes: the ETag is the sha256) -> 307 to a signed bucket link -> the bytes."""
    source = await viewer.pdf_source(user_id, document_id)
    etag = f'"{source.sha256}"'
    disposition = content_disposition(source.filename, attachment=download)
    headers = {"ETag": etag, "Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff",
               "Accept-Ranges": "bytes", "Content-Disposition": disposition}
    if etag_matches(request.headers.get("if-none-match"), source.sha256):
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    if url := await viewer.direct_url(source, disposition):
        # 307: the browser repeats the same GET (with its Range header) at the bucket. no-store: the link expires,
        # so a cached redirect must never be reused; every visit asks here again (and the access check runs).
        return Response(status_code=status.HTTP_307_TEMPORARY_REDIRECT,
                        headers={"Location": url, "Cache-Control": "private, no-store",
                                 "Referrer-Policy": "no-referrer"})
    data = await viewer.read(source)
    size = len(data)
    wanted = request.headers.get("range")
    if_range = request.headers.get("if-range")
    if wanted and (if_range is None or etag_matches(if_range, source.sha256)):
        span = byte_range(wanted, size)
        if span == "unsatisfiable":
            return Response(status_code=status.HTTP_416_RANGE_NOT_SATISFIABLE,
                            headers={**headers, "Content-Range": f"bytes */{size}"})
        if span is not None:
            start, end = span
            return Response(data[start:end + 1], status_code=status.HTTP_206_PARTIAL_CONTENT,
                            media_type="application/pdf",
                            headers={**headers, "Content-Range": f"bytes {start}-{end}/{size}"})
    return Response(data, media_type="application/pdf", headers=headers)


@router.post("/documents/{document_id}/locate", response_model=PdfLocation)
async def locate_quote(body: LocateRequest, document_id: int = Path(ge=1, le=MAX_ID),
                       viewer: PdfViewService = Depends(get_pdf_view_service),
                       user_id: int = Depends(require_user_id)) -> PdfLocation:
    """Where the quote sits on the PDF's pages (method exact / fuzzy / passage / none)."""
    return await viewer.locate(user_id, document_id, body.quote, body.passage)


@router.get("/papers/{paper_id}/document", response_model=PaperDocument)
async def paper_document(paper_id: int = Path(ge=1, le=MAX_ID), topic_id: int | None = Query(None, ge=1, le=MAX_ID),
                         viewer: PdfViewService = Depends(get_pdf_view_service),
                         user_id: int = Depends(require_user_id)) -> PaperDocument:
    """The paper's stored file you may open ({document_id, pdf}); 404 if the paper is in none of your topics."""
    return await viewer.paper_document(user_id, paper_id, topic_id)


# ---------- HTTP helpers ----------

def etag_matches(header: str | None, sha256: str) -> bool:
    """If-None-Match / If-Range: '"<sha>"', 'W/"<sha>"', a list of them, or '*'."""
    if not header:
        return False
    for tag in header.split(","):
        tag = tag.strip()
        if tag == "*" or tag.removeprefix("W/").strip('"') == sha256:
            return True
    return False


RANGE = re.compile(r"^bytes=(\d*)-(\d*)$")


def byte_range(header: str, size: int) -> tuple[int, int] | str | None:
    """One range -> (first byte, last byte), inclusive; "unsatisfiable" -> 416; None -> send the whole file
    (several ranges, or a header we don't understand: RFC 9110 lets a server ignore Range)."""
    match = RANGE.match(header.strip().replace(" ", ""))
    if not match or (not match.group(1) and not match.group(2)):
        return None
    first, last = match.groups()
    if not first:                                  # bytes=-500: the last 500 bytes
        length = int(last)
        if length == 0 or size == 0:
            return "unsatisfiable"
        return max(size - length, 0), size - 1
    start = int(first)
    end = min(int(last), size - 1) if last else size - 1
    if start >= size or (last and int(last) < start):
        return "unsatisfiable"
    return start, end


UNSAFE = re.compile(r'[^A-Za-z0-9._ -]+')


def content_disposition(filename: str, *, attachment: bool = False) -> str:
    """inline; filename="<ASCII only, no quotes/slashes>"; filename*=UTF-8''<the real name, percent-encoded>.
    attachment=True: "attachment; ..." (save as a file). After a redirect to the bucket the browser ignores the
    <a download> attribute (another origin), so this header is what makes Download download."""
    plain = unicodedata.normalize("NFKD", filename).encode("ascii", "ignore").decode()
    plain = UNSAFE.sub("_", plain).strip(" .") or "document.pdf"
    if not plain.lower().endswith(".pdf"):
        plain += ".pdf"
    kind = "attachment" if attachment else "inline"
    return f"{kind}; filename=\"{plain}\"; filename*=UTF-8''{url_quote(filename, safe='')}"
