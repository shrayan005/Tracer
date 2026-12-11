"""Data access for the topics and topic_papers tables."""

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.models import Paper, Topic, TopicPaper, TopicSynthesis


class TopicRepository:
    def __init__(self, session: AsyncSession):
        self.session = session
        self._links: dict[tuple[int, int], TopicPaper] = {}      # filled by load_links

    async def create(self, query: str, *, user_id: int, field: str | None = None,
                     clarified_query: str | None = None) -> Topic:
        topic = Topic(query=query.strip(), user_id=user_id, field=field, clarified_query=clarified_query)
        self.session.add(topic)
        await self.session.flush()
        return topic

    async def get(self, topic_id: int) -> Topic | None:
        return await self.session.get(Topic, topic_id)

    async def summaries(self, user_id: int, limit: int = 50) -> list[dict]:
        """The user's topics, newest first, with their selected-paper count and whether they were analysed.
        ONE query (counts via a join + GROUP BY), not one query per topic."""
        analysed = select(TopicSynthesis.topic_id).where(TopicSynthesis.topic_id == Topic.id).exists()
        query = (select(Topic.id, Topic.query, Topic.field, Topic.created_at, Topic.run_stats.is_not(None),
                        func.count(TopicPaper.rank), analysed)
                 .outerjoin(TopicPaper, (TopicPaper.topic_id == Topic.id) & TopicPaper.rank.is_not(None))
                 .where(Topic.user_id == user_id).group_by(Topic.id).order_by(Topic.id.desc()).limit(limit))
        keys = ("id", "query", "field", "created_at", "has_results", "papers", "analysed")
        return [dict(zip(keys, row)) for row in await self.session.execute(query)]

    async def link_paper(self, topic_id: int, paper_id: int, found_by: list[dict]) -> None:
        """Record that this topic's search found this paper (merging 'found_by' if already linked)."""
        link = await self.session.get(TopicPaper, (topic_id, paper_id))   # look up by the 2-part key
        if link is None:
            self.session.add(TopicPaper(topic_id=topic_id, paper_id=paper_id, found_by=found_by))
        else:
            link.found_by = link.found_by + [f for f in found_by if f not in link.found_by]
        await self.session.flush()

    async def papers_for_topic(self, topic_id: int) -> list[Paper]:
        query = (select(Paper).join(TopicPaper, TopicPaper.paper_id == Paper.id)
                 .where(TopicPaper.topic_id == topic_id).order_by(Paper.id))
        return list(await self.session.scalars(query))

    async def screened(self, topic_id: int) -> list[tuple[TopicPaper, Paper]]:
        """Every candidate the LLM screened for this topic (relevance saved), most relevant first."""
        query = (select(TopicPaper, Paper).join(Paper, Paper.id == TopicPaper.paper_id)
                 .where(TopicPaper.topic_id == topic_id, TopicPaper.relevance.is_not(None))
                 .order_by(TopicPaper.relevance.desc(), Paper.id))
        return [(link, paper) for link, paper in await self.session.execute(query)]

    # ---------- research results (milestone 3) ----------

    async def load_links(self, topic_id: int) -> int:
        """Load all of the topic's links in ONE query and keep them here (11 Dec 2026): the save_* calls below then
        find each link without a query, so saving a run's results costs 1 SELECT instead of one per screened +
        picked paper (100-200). Kept in a dict on purpose: the session's identity map holds rows only weakly, so
        loaded-then-dropped rows are gone again by the time session.get looks (measured: 4 SELECTs, not 1).
        Returns how many links were loaded."""
        rows = await self.session.scalars(select(TopicPaper).where(TopicPaper.topic_id == topic_id))
        self._links.update({(link.topic_id, link.paper_id): link for link in rows})
        return sum(1 for key in self._links if key[0] == topic_id)

    async def _link(self, topic_id: int, paper_id: int) -> TopicPaper:
        link = self._links.get((topic_id, paper_id)) or await self.session.get(TopicPaper, (topic_id, paper_id))
        if link is None:
            raise ValueError(f"paper {paper_id} is not linked to topic {topic_id}")
        return link

    async def save_screening(self, topic_id: int, paper_id: int, *, relevance: int, reason: str,
                             study_type: str) -> None:
        link = await self._link(topic_id, paper_id)
        link.relevance, link.relevance_reason, link.study_type = relevance, reason, study_type

    async def save_selection(self, topic_id: int, paper_id: int, *, rank: int, score: float,
                             score_parts: dict, trust: dict, summary: dict | None) -> None:
        link = await self._link(topic_id, paper_id)
        link.rank, link.score, link.score_parts = rank, score, score_parts
        link.trust, link.summary = trust, summary

    async def next_rank(self, topic_id: int) -> int:
        """The rank for a paper added to the topic now: one after its last. Locks the topic's row until the
        transaction ends (SELECT ... FOR UPDATE), so two papers added at once (two uploads) can't take the same
        rank: the second waits, then sees the first one's rank. Call it in the transaction that saves the rank."""
        await self.session.execute(select(Topic.id).where(Topic.id == topic_id).with_for_update())
        last = await self.session.scalar(select(func.max(TopicPaper.rank)).where(TopicPaper.topic_id == topic_id))
        return (last or 0) + 1

    async def save_summary(self, topic_id: int, paper_id: int, summary: dict) -> None:
        """Replace ONE selected paper's summary (e.g. after an extraction fix), leaving its rank and score."""
        link = await self._link(topic_id, paper_id)
        link.summary = summary

    async def save_run(self, topic_id: int, *, plan: dict, run_stats: dict) -> None:
        topic = await self.get(topic_id)
        if topic is None:
            raise ValueError(f"topic {topic_id} does not exist")
        topic.plan, topic.run_stats = plan, run_stats
        await self.session.flush()

    async def save_adjusted_trust(self, topic_id: int, paper_id: int, trust: dict) -> None:
        link = await self._link(topic_id, paper_id)
        link.adjusted_trust = trust

    async def save_synthesis(self, topic_id: int, *, connections: list[dict], gaps: dict | None,
                             flags: list[str]) -> None:
        """Store (or replace) a topic's connections and gaps."""
        row = await self.session.get(TopicSynthesis, topic_id)
        if row is None:
            self.session.add(TopicSynthesis(topic_id=topic_id, connections=connections, gaps=gaps, flags=flags))
        else:
            row.connections, row.gaps, row.flags = connections, gaps, flags
        await self.session.flush()

    async def save_ideas(self, topic_id: int, ideas: dict) -> None:
        """Store (or replace) a topic's research ideas. The topic is analysed first, so its synthesis row exists."""
        row = await self.session.get(TopicSynthesis, topic_id)
        if row is None:
            self.session.add(TopicSynthesis(topic_id=topic_id, connections=[], gaps=None, flags=[], ideas=ideas))
        else:
            row.ideas = ideas
        await self.session.flush()

    async def get_synthesis(self, topic_id: int) -> TopicSynthesis | None:
        return await self.session.get(TopicSynthesis, topic_id)

    async def selected(self, topic_id: int) -> list[tuple[TopicPaper, Paper]]:
        """The selected papers of a topic (rank set), best first, with their stored results."""
        query = (select(TopicPaper, Paper).join(Paper, TopicPaper.paper_id == Paper.id)
                 .where(TopicPaper.topic_id == topic_id, TopicPaper.rank.is_not(None))
                 .order_by(TopicPaper.rank))
        return [(link, paper) for link, paper in (await self.session.execute(query)).all()]
