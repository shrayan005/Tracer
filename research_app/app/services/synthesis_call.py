"""
Connections + the gap write-up in ONE LLM call (SYNTHESIS_ONE_CALL, 8 Dec 2026). Off by default.

Before: two calls per topic, connect (~2.0k input tokens, groq) and the gap write-up (~0.6k, gemini). Both read
the same papers, and on the free tiers the number of requests runs out first, not tokens. Here one prompt holds
both tasks and one answer (SynthesisAnswer) holds both results. Nothing about the checks changes:

    prompts      the SAME two prompts as the separate calls (connection_service / gap_service), one after the other
    checks       finish_connect() and finish_gaps() run on each half, exactly as on the separate answers; the
                 write-up's numbers are checked against the gaps prompt ALONE (the claims are full of numbers)
    falls back   when only one task needs a call (fewer than 2 papers with claims, or no counted gaps), the caller
                 uses the separate path: there is nothing to merge
    a failure    both halves fail together: no connections + CONNECT_FAILED, no write-up + WRITE_UP_FAILED (the
                 synthesis then keeps the previous run's results, as for the separate calls)
    reuse        one cache entry, keyed by the combined prompt and model; stored only when the routed model answered
                 and the write-up passed its checks (otherwise the next run asks again)
"""

from dataclasses import dataclass

from app.common.logging import get_logger
from app.domain.errors import LlmError
from app.domain.schemas import Connection, Connections, EvidenceGaps, SynthesisAnswer
from app.integrations.llm.gateway import LlmGateway, cache_key
from app.services.connection_service import CONNECT_FAILED, PaperInput, finish_connect, prepare_connect
from app.services.gap_service import WRITE_UP_FAILED, PaperFacts, finish_gaps, prepare_gaps

log = get_logger(__name__)
SYNTHESIS_VERSION = "synthesis-2"      # part of the reuse key; bump when the answer's meaning changes

COMBINED_PROMPT = """You do TWO separate tasks for one literature review. Answer both in ONE JSON object:
TASK 1 goes in the field "gaps", TASK 2 in the field "groups". Do each task only from its own data and rules.
TASK 1 is short; TASK 2 is the main work: give it the same care as if it were the only task.

===== TASK 1: the gaps write-up (field "gaps", with "summary" and "next_studies") =====
{gaps}

===== TASK 2: connections (field "groups") =====
{connect}"""


@dataclass
class Combined:
    connections: list[Connection]
    connection_flags: list[str]
    gaps: EvidenceGaps
    entry: dict | None                 # the cache entry to store under "synthesis" (None: ask again next time)
    reused: bool = False               # answered from the previous run's entry (no LLM call)


class CombinedSynthesis:
    def __init__(self, gateway: LlmGateway, max_tokens: int = 8000):
        self.gateway = gateway
        self.max_tokens = max_tokens   # connect's 6000 + the write-up's 2000

    async def run(self, brief: str, papers: list[PaperInput], facts: list[PaperFacts], field: str = "general",
                  reuse: dict | None = None) -> Combined | None:
        """Both tasks from one call. None: only one task (or neither) needs a call, so use the separate path."""
        plan = prepare_connect(brief, papers)
        gaps, gaps_prompt = prepare_gaps(brief, facts, field)
        if plan is None or gaps_prompt is None:
            return None
        messages = [{"role": "user", "content": COMBINED_PROMPT.format(connect=plan.prompt, gaps=gaps_prompt)}]
        routed = self.gateway.providers_for("synthesis")[0]
        key = cache_key(SYNTHESIS_VERSION, routed.name, routed.model, messages, SynthesisAnswer)
        reused = bool(reuse and reuse.get("key") == key)
        if reused:
            answer, provider = SynthesisAnswer.model_validate(reuse["output"]), reuse.get("provider", routed.name)
            log.info("connections + gap write-up reused: same prompt as the last run (no LLM call)")
        else:
            try:
                answer, result = await self.gateway.complete_structured(
                    messages, SynthesisAnswer, purpose="synthesis", max_tokens=self.max_tokens)
            except LlmError as e:
                log.warning("connections + gap write-up failed: %s", e)
                gaps.flags.append(WRITE_UP_FAILED)
                return Combined([], [CONNECT_FAILED], gaps, None)
            provider = result.provider
        connections, flags = finish_connect(plan, Connections(groups=answer.groups), provider, routed.name)
        passed = finish_gaps(gaps, answer.gaps, gaps_prompt)       # numbers checked against the gaps prompt only
        entry = ({"key": key, "provider": provider, "output": answer.model_dump(mode="json")}
                 if provider == routed.name and passed else None)
        return Combined(connections, flags, gaps, entry, reused)
