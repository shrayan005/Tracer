"""
Search agent: the DECISION step of the agentic search (the loop lives in discovery_service.py).

After a round of searching, the LLM sees what was searched and what came back:
    queries run      + how many papers each found (and how many only that query found)
    top titles       the best-ranked candidates (most-found, most-cited first)
    new finds        for each query of the LAST round, a few papers ONLY it found. Measured (24 Nov 2026):
                     without these the top titles hardly change between rounds (a paper one new query found
                     is never "most-found"), so the LLM never saw what its own queries brought and kept
                     asking for more populations instead of stopping
and answers: which studies seem missing (gaps), stop (done) or search these new queries.

"The LLM proposes, code checks": clean_new() drops repeated, too long and extra queries, so a bad
suggestion can cost at most one wasted search, never a runaway loop.

CodeSearchAgent (30 Nov 2026) makes the same decision WITHOUT an LLM call, and is the default
(SEARCH_AGENT_MODE=code). What the LLM did, and how code does it here:
    new queries   the LLM's best queries were the topic in other words titles use ("older women creatine
                  strength"). Code builds exactly that: the topic with ONE of its two-word phrases swapped for
                  a sibling phrase the best-matching titles use ("older adults" -> "older women", "muscle
                  strength" -> "muscle mass"), the other phrase kept as anchor. Once variants have run, the
                  phrase whose variants found more on-topic papers goes first (topic_variants, mine_queries).
    stop          the LLM never said done (measured 24 Nov: 0 of ~10 runs). Code stops when no unsearched
                  variant is left, or when the last agent round found fewer than `min_new` new on-topic papers.
Measured on the creatine recall case (30 Nov 2026, same stored plan, 2 extra rounds): recall at search 0.483
with 0 LLM calls, the same queries every run; the LLM agent gave 0.24-0.59 (runs of 24-30 Nov).
"""

import re
from collections import Counter

from app.domain.schemas import Candidate, SearchReview
from app.integrations.llm.gateway import LlmGateway
from app.services.planning_service import _clean_queries
from app.services.prefilter import STOPWORDS, keywords, prefilter

MAX_TITLES = 25          # ~20 tokens each: 25 titles ~ 500 tokens; all 69 would cost ~3x for little gain
NEW_FINDS_PER_QUERY = 4  # titles only one last-round query found, shown per query
MAX_NEW_QUERIES = 3
MAX_QUERY_WORDS = 5      # databases match words literally: long queries find less

REVIEW_PROMPT = """You review one round of an academic literature search.
You see the queries already run, how many papers each found (and how many ONLY that query found),
and the top titles found so far. Each search returns at most a fixed number of papers: a query
marked "limit reached" was cut off and more matching papers exist. A query that found nothing
no other query found adds nothing new.

Think about which kinds of relevant studies are probably still missing: other sexes or age groups,
other populations, combined treatments, other outcomes, or other wording that studies use for the
same thing. Then either stop or suggest up to 3 new queries.

You also see, for each query of the LAST round, a few papers that ONLY that query found. Judge from them
whether that kind of search paid off: if they are off-topic or minor, don't search more angles like it.
Say done=true when the gaps left are unlikely to add relevant studies; more searching is not free.

Rules for new queries:
- each 2-5 words, no quotes or boolean operators, the topic's core term plus the missing angle
- use the plain words study TITLES use, not formal labels: "older women", "young men", "children",
  not "female older adults", "male participants" or "pediatric population". Databases match words
  literally, so one query per wording (e.g. one for women, one for men) finds more than a mixed one
- never repeat or merely rephrase a query that was already run
- never copy a title
Say done=true when the titles already cover the topic's populations and angles well."""


def round_summary(candidates: list[Candidate], queries: list[str]) -> dict[str, tuple[int, int]]:
    """{query: (papers it found, papers ONLY it found)} for one round's merged candidates."""
    found, only = Counter(), Counter()
    for c in candidates:
        by = {f.query for f in c.found_by}
        found.update(by)
        if len(by) == 1:
            only.update(by)
    return {q: (found[q], only[q]) for q in queries}


def new_finds(candidates: list[Candidate], queries: list[str],
              per_query: int = NEW_FINDS_PER_QUERY) -> dict[str, list[str]]:
    """{query: titles of papers ONLY that query found} for the given (last round's) queries, best first."""
    finds: dict[str, list[str]] = {q: [] for q in queries}
    for c in candidates:                                   # already sorted: most-found, most-cited first
        by = {f.query for f in c.found_by}
        if len(by) == 1:
            (q,) = by
            if q in finds and len(finds[q]) < per_query:
                finds[q].append(c.paper.title)
    return finds


def clean_new(suggested: list[str], tried: list[str]) -> list[str]:
    """Keep at most 3 short queries that were not run before (case and spacing ignored)."""
    seen = {" ".join(q.lower().split()) for q in tried}
    kept = []
    for q in _clean_queries(suggested, limit=len(suggested) or 1):
        if q.lower() in seen or len(q.split()) > MAX_QUERY_WORDS:
            continue
        kept.append(q)
    return kept[:MAX_NEW_QUERIES]


class SearchAgent:
    def __init__(self, gateway: LlmGateway):
        self.gateway = gateway

    async def review(self, brief: str, summary: dict[str, tuple[int, int]],
                     titles: list[str], limit: int, finds: dict[str, list[str]] | None = None,
                     candidates: list[Candidate] | None = None) -> SearchReview:
        """`limit` = papers one search may return: reaching it means the query was cut off.
        `finds` = {last round's query: papers only it found} (see new_finds). `candidates` is unused
        here (the code agent needs them; the LLM sees titles only)."""
        runs = "\n".join(f"- {q!r}: {n} papers{' (limit reached: more exist)' if n >= limit else ''}, "
                         f"{only} found by no other query" for q, (n, only) in summary.items())
        top = "\n".join(f"- {t}" for t in titles[:MAX_TITLES])
        content = f"Topic: {brief}\n\nQueries run:\n{runs}\n\nTop {min(len(titles), MAX_TITLES)} titles:\n{top}"
        if finds:
            blocks = [f"{q!r}:\n" + ("\n".join(f"  - {t}" for t in ts) if ts else "  (nothing new)")
                      for q, ts in finds.items()]
            content += "\n\nWhat the last round's queries found that no other query did:\n" + "\n".join(blocks)
        messages = [{"role": "system", "content": REVIEW_PROMPT}, {"role": "user", "content": content}]
        review, _ = await self.gateway.complete_structured(messages, SearchReview,
                                                           purpose="search_review", max_tokens=600)
        review.new_queries = clean_new(review.new_queries, list(summary))   # code checks the LLM
        if not review.new_queries:
            review.done = True          # nothing usable left to search: stopping is the only option
        return review


# ---------- the same decision made by code (no LLM call) ----------

# Words that make a phrase about the study's design or wording, not about WHAT was studied.
# A query "creatine randomized controlled" or "creatine improves muscular" finds nothing new.
GENERIC_WORDS = STOPWORDS | {
    "randomized", "randomised", "controlled", "trial", "trials", "double", "blind", "blinded", "placebo",
    "systematic", "meta", "narrative", "reviews", "studies", "pilot", "preliminary", "evidence", "update",
    "effects", "impact", "influence", "role", "improves", "improve", "improved", "enhances", "enhance",
    "increases", "increase", "reduces", "reduce", "does", "not", "can", "may", "versus", "between",
    "after", "following", "from", "into", "its", "their", "new", "novel", "potential", "possible", "use",
    "changes", "response", "responses", "associated", "association", "relationship", "comparison",
    "comparative", "different", "current", "future", "applications", "benefits", "insights", "importance",
    "without", "combined", "combination", "plus", "alone", "via", "toward", "towards", "what", "how", "why",
}
MINE_TITLES = 50        # best-matching titles (that name the core term) phrases are mined from
MIN_NEW_ON_TOPIC = 3    # an agent round that found fewer new on-topic papers than this ends the search


def tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def stem(word: str) -> str:
    """'adults' and 'adult' are the same word for a variant ('older adult' is not a new angle)."""
    return word[:-1] if word.endswith("s") and not word.endswith("ss") else word


def core_term(queries: list[str]) -> str | None:
    """The word most queries share (e.g. 'creatine'): every new query is anchored on it."""
    counts = Counter(w for q in queries for w in keywords([q]) if w not in GENERIC_WORDS and not w.isdigit())
    if not counts:
        return None
    first = {w: i for i, w in reversed(list(enumerate(w for q in queries for w in tokens(q))))}
    return min(counts, key=lambda w: (-counts[w], first.get(w, 0)))   # ties: the word named first


def phrases(text: str, core: str | None) -> list[tuple[str, str]]:
    """Adjacent content-word pairs, in order ('older adults', 'muscle strength'); never the core term,
    never across punctuation ('weight, body composition' has no pair 'weight body')."""
    pairs = []
    for part in re.split(r"[,:;.!?()\[\]/]", text):
        words = tokens(part)
        good = [len(w) > 2 and not w.isdigit() and w not in GENERIC_WORDS and w != core for w in words]
        pairs += [(words[i], words[i + 1]) for i in range(len(words) - 1) if good[i] and good[i + 1]]
    return list(dict.fromkeys(pairs))


def on_topic_titles(candidates: list[Candidate], tried: list[str], core: str) -> list[str]:
    """Titles that name the core term, best query match first."""
    ranked = prefilter(candidates, tried, keep=len(candidates))
    return [c.paper.title for c in ranked if core in tokens(c.paper.title)][:MINE_TITLES]


def topic_variants(topic: str, core: str, titles: list[str]) -> list[list[str]]:
    """The topic with ONE of its phrases swapped for a sibling the titles use, the other kept as anchor:
    'creatine supplementation and muscle strength in older adults' -> 'creatine older women muscle strength',
    'creatine muscle mass older adults'. A sibling keeps one word of the phrase in the same place.
    One list per topic phrase (at most 2), most-used siblings first."""
    anchors = phrases(topic, core)[:2]
    per_anchor: list[list[str]] = []
    for k, (a, b) in enumerate(anchors):
        seen: Counter = Counter()
        for title in titles:                                  # best titles first: ties keep that order
            for x, y in phrases(title, core):
                if (x == a) != (y == b) and len({stem(x), stem(y), stem(a), stem(b)}) == 3:
                    seen[(x, y)] += 1                         # exactly one word kept, in the same place
        # Phrases can share a word ('flow restriction' + 'restriction training'): the swapped phrase's words
        # leave the anchor too, else a query repeats them ('blood flow restricted restriction training',
        # eval of 1 Dec 2026, 4 of 6 cases)
        other = [w for i, p in enumerate(anchors) if i != k for w in p if w not in (a, b)]
        per_anchor.append([" ".join(dict.fromkeys([core, x, y, *other])) for (x, y), _ in seen.most_common()])
    return per_anchor


def anchor_yield(topic: str, core: str, candidates: list[Candidate], tried: list[str]) -> list[float | None]:
    """Per topic phrase: on-topic papers ONLY its variants found, per variant run (None: none run yet).
    A variant of phrase k keeps the other phrase whole and does not hold phrase k whole."""
    anchors = phrases(topic, core)[:2]
    only = Counter()
    for c in candidates:
        by = {f.query for f in c.found_by}
        if len(by) == 1 and core in tokens(c.paper.title):
            only.update(by)
    result: list[float | None] = []
    for k, anchor in enumerate(anchors):
        others = [p for i, p in enumerate(anchors) if i != k]
        runs = [q for q in tried[1:] if not set(anchor) <= set(tokens(q))
                and others and all(set(o) <= set(tokens(q)) for o in others)]
        result.append(sum(only[q] for q in runs) / len(runs) if runs else None)
    return result


def searched(query: str, tried: list[str]) -> bool:
    """True if some query already run holds all of this query's words (singular = plural)."""
    words = {stem(w) for w in tokens(query)}
    return any(words <= {stem(w) for w in tokens(q)} for q in tried)


def mine_queries(candidates: list[Candidate], tried: list[str], limit: int = MAX_NEW_QUERIES) -> list[str]:
    """New queries: variants of the topic (tried[0]) in the wording of the best-matching titles (pure code).
    Once variants have run, the topic phrase whose variants found more on-topic papers alone (per query) goes
    first, and one that found less than half as many is dropped: a guard against searching an angle that
    does not pay off (on creatine both paid: 3.5 vs 4 papers per query, so both were kept)."""
    core = core_term(tried)
    if core is None or not tried:
        return []
    titles = on_topic_titles(candidates, tried, core)
    # A topic without a two-word phrase ('biomechanics of triceps') gets no variants: tried on the triceps case,
    # mining any phrase titles share drifted to 'triceps surae' (the calf muscle). No new round beats drifting.
    lists = [[q for q in v if not searched(q, tried)] for v in topic_variants(tried[0], core, titles)]
    yields = anchor_yield(tried[0], core, candidates, tried)
    known = [y for y in yields if y is not None]
    if known:
        best = max(known)
        keep = [y is None or y >= best / 2 for y in yields]
        order = sorted(range(len(lists)), key=lambda k: -(yields[k] if yields[k] is not None else best))
        lists = [lists[k] for k in order if keep[k]]
    merged = []
    for rank in range(max((len(v) for v in lists), default=0)):   # round-robin over the (kept) phrases
        merged += [v[rank] for v in lists if rank < len(v)]
    return clean_new(merged, tried)[:limit]


def new_on_topic(candidates: list[Candidate], last_round: list[str], core: str | None) -> int:
    """Papers found ONLY by the last round's queries whose title names the core term."""
    last = set(last_round)
    return sum(1 for c in candidates
               if {f.query for f in c.found_by} <= last and (core is None or core in tokens(c.paper.title)))


class CodeSearchAgent:
    """The search agent's decision without an LLM: same interface as SearchAgent.review."""

    def __init__(self, min_new: int = MIN_NEW_ON_TOPIC):
        self.min_new = min_new

    async def review(self, brief: str, summary: dict[str, tuple[int, int]], titles: list[str], limit: int,
                     finds: dict[str, list[str]] | None = None,
                     candidates: list[Candidate] | None = None) -> SearchReview:
        tried = list(summary)
        last_round = list(finds or {})
        core = core_term(tried)
        if not candidates:
            return SearchReview(gaps="no candidates to learn from", done=True)
        if last_round and set(last_round) != set(tried):           # the last round was ours: did it pay off?
            found = new_on_topic(candidates, last_round, core)
            if found < self.min_new:
                return SearchReview(gaps=f"the last round found {found} new papers on '{core}' "
                                         f"(fewer than {self.min_new}): more searching is unlikely to pay off",
                                    done=True)
        queries = mine_queries(candidates, tried)
        if not queries:
            return SearchReview(gaps="no unsearched wording left in the titles", done=True)
        return SearchReview(gaps="titles use wording no query searched yet: " + "; ".join(queries),
                            done=False, new_queries=queries)
