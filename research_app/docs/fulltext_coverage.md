# Full-text coverage: what was tried (3 Dec 2026)

Starting point: 99 of the 179 distinct selected papers (28 topics) were read from a full text; 80 were
abstract-only. Mostly sports-science and medical journals: 66 of the misses have a PMID, 24 are marked open
access somewhere. Only legal open-access copies are used; a blocked page is recorded, never worked around.

## Routes tested on the 80 misses

| Route | Recovered | Why not |
|---|---|---|
| PMC OA web service (oa.fcgi) | 0 | 404 for these articles: not in the PMC open-access subset |
| Europe PMC render page | 0 | Cloudflare 403 |
| PMC article PDF page | 0 | reCAPTCHA |
| Semantic Scholar openAccessPdf | 0 | the publisher URLs answer 403 |
| Europe PMC search (full text flag) | 0 | none flagged |
| OpenAlex: every open-access location's pdf_url | 0 | already used by `openalex-location`; nothing new |
| Crossref has-preprint / OpenAlex title search / arXiv / OSF | 0 | no preprint copies of these papers |
| OpenAlex repository landing pages (`openalex-landing`) | **1** | see below |

## The new route: `openalex-landing`

OpenAlex lists open-access repository locations that have a landing page but no `pdf_url`. Some of these
pages name their PDF in a `<meta name="citation_pdf_url">` tag, which the existing landing-page downloader
already follows. The finder now adds these pages last (after Unpaywall's own landing pages), skipping
PubMed / PMC / Europe PMC pages (66 abstract pages, none with a PDF). Across the 80 misses that is 8 extra
page visits.

Result, measured with `cli fulltext refresh --all --dry-run` and a real `--topic 1` run:
**99 → 100 of 179.** Paper 8 (a UPenn ScholarlyCommons author manuscript) is now read from the full text;
its quality checklist went from "not judged (abstract only)" to 3.5/7. The re-read used 14.6k LLM tokens.

## What is left

The remaining misses are paywalled. The two legal levers:
- **CORE** (`CORE_API_KEY`, free at core.ac.uk): aggregates university repositories; the client exists but
  is untested on these papers because no key is set.
- **Uploads**: a user who has the PDF (library access) uploads it to the topic.
