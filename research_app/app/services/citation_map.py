"""
Who cites whom among a topic's selected papers (the paper map, 3 Dec 2026).

One OpenAlex request reads every paper's reference list (50 per request); a link is kept when the cited work is
another paper of the same topic. No LLM. The answer depends only on the set of OpenAlex ids, so it is cached in
Redis by a hash of that set for a week (reference lists of published papers rarely change). A failure never
breaks the map: it then shows the agree/disagree lines only (`available` False).
"""

import hashlib
import json

import redis.asyncio as aioredis

from app.common.logging import get_logger
from app.domain.errors import SourceError
from app.domain.schemas import CitationLink, CitationLinks

log = get_logger(__name__)

TTL_SECONDS = 7 * 24 * 3600


def cache_key(openalex_ids: list[str]) -> str:
    digest = hashlib.sha256("|".join(sorted(set(openalex_ids))).encode()).hexdigest()[:32]
    return f"citemap:v1:{digest}"


def links_between(reference_lists: dict[str, list[str]], paper_of: dict[str, int]) -> list[CitationLink]:
    """{work: works it cites} -> links between the papers of `paper_of` (OpenAlex id -> paper id), no self-links."""
    links = {(paper_of[work], paper_of[ref]) for work, refs in reference_lists.items() if work in paper_of
             for ref in refs if ref in paper_of and ref != work}
    return [CitationLink(citing=a, cited=b) for a, b in sorted(links)]


class CitationMap:
    def __init__(self, openalex, redis: aioredis.Redis | None, ttl_seconds: int = TTL_SECONDS):
        self.openalex = openalex              # OpenAlexClient (None: OpenAlex switched off)
        self.redis = redis
        self.ttl_seconds = ttl_seconds

    async def links(self, papers: list[tuple[int, str | None]]) -> CitationLinks:
        """`papers` = (paper id, OpenAlex id or None) of the topic's selected papers."""
        paper_of = {oa: pid for pid, oa in papers if oa}
        if len(paper_of) < 2:
            return CitationLinks(checked=len(paper_of))
        if self.openalex is None:
            return CitationLinks(available=False)
        key = cache_key(list(paper_of))
        cached = await self._get(key)
        if cached is not None:
            # the cache stores OpenAlex ids, so a paper id change (re-import) can never show a wrong link
            return CitationLinks(links=links_between(cached, paper_of), checked=len(paper_of))
        try:
            lists = await self.openalex.reference_lists(list(paper_of))
        except SourceError as e:
            log.warning("paper map: reference lists unavailable: %s", e)
            return CitationLinks(available=False)
        inside = {work: [r for r in refs if r in paper_of] for work, refs in lists.items()}
        await self._put(key, inside)
        return CitationLinks(links=links_between(inside, paper_of), checked=len(paper_of))

    async def _get(self, key: str) -> dict[str, list[str]] | None:
        if self.redis is None:
            return None
        try:
            value = await self.redis.get(key)
            return json.loads(value) if value else None
        except (aioredis.RedisError, ValueError) as e:
            log.warning("paper map cache unavailable (get): %s", e)
            return None

    async def _put(self, key: str, value: dict[str, list[str]]) -> None:
        if self.redis is None:
            return
        try:
            await self.redis.set(key, json.dumps(value), ex=self.ttl_seconds)
        except aioredis.RedisError as e:
            log.warning("paper map cache unavailable (set): %s", e)
