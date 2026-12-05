"""
Questions over papers (step 7.7): does retrieval find the right passages, and are the answers grounded?

Gold (evals/gold/ask.yaml): questions with the case paper(s) that hold the answer, plus questions the papers do
NOT cover. The suite asks each one over the frozen case's papers (their stored passages), with the real
retrieval and the real answer step, and measures:

    retrieval_recall      an expected paper is among the passages found (the answer can't be better than this)
    answered_correctly    answerable questions answered AND citing an expected paper
    declined_correctly    unanswerable questions declined (answered=false), not guessed
    quotes_ok             answer sentences whose quote AND numbers passed the code check
  4 Dec 2026, for questions with `mentions` (the fact itself, e.g. "5 g"): the paper-level metrics above can't see
  a right paper with a wrong number, or the right paper's wrong passage
    evidence_recall       the fact is in a passage OF AN EXPECTED PAPER that was sent to the LLM
    facts_correct         answered, citing an expected paper, AND the answer states the fact
    passages / chars      sent to the LLM per question (what more passages or small-to-big cost, next to tokens)

The passages come from the app's own Ask search (AskService._search: per-paper cap, two-part questions, and the
dynamic k / small-to-big settings), k = --k or the Short answer's 8.
"""

import re

from app.common.timing import Timings
from app.evals.cases import EvalCase, db_ids
from app.evals.labels import GOLD_DIR, read_yaml
from app.evals.runner import Services, SuiteResult, suite
from app.domain.schemas import Answer
from app.services.ask_service import PASSAGES

ASK = GOLD_DIR / "ask.yaml"
EXTRA = GOLD_DIR / "ask_extra.yaml"          # more questions with facts (4 Dec 2026), asked by the same suite


def ask_gold() -> list[dict]:
    return [q for path in (ASK, EXTRA) for q in (read_yaml(path) or {}).get("questions", [])]


@suite("ask")
async def ask(cases: list[EvalCase], services: Services) -> SuiteResult:
    return await _ask(cases, services, answer=True)


@suite("ask-retrieval")
async def ask_retrieval(cases: list[EvalCase], services: Services) -> SuiteResult:
    """The ask suite's search half only, NO LLM call: evidence_recall, retrieval_recall and passages/chars per
    question. Free, so settings (k, refill, dynamic k, neighbours) can be compared before paying for answers."""
    metrics, details = await _ask(cases, services, answer=False)
    keep = ("questions", "retrieval_recall", "evidence_recall", "passages_per_question", "chars_per_question")
    return {k: v for k, v in metrics.items() if k in keep}, [d for d in details if not d.startswith(("WRONG", "FACT MISSED"))]


async def _ask(cases: list[EvalCase], services: Services, answer: bool) -> SuiteResult:
    answer_it = answer
    if services.asker is None:
        raise ValueError("the ask suite needs the ask service")
    k = services.ask_k or PASSAGES
    by_name = {c.name: c for c in cases}
    found = answerable = right = unanswerable = declined = sentences = sentences_ok = 0
    with_facts = evidence = facts = passages = chars = asked = 0
    details = [f"SETTINGS · k={k} · {services.asker.passages}"]
    for q in ask_gold():
        case = by_name.get(q["case"])
        if case is None:
            continue
        ids = db_ids(case)                                         # frozen keys -> today's database ids
        papers = {ids[p.key]: (i, p.label) for i, p in enumerate(case.papers, start=1)}
        hits = await services.asker._search(q["question"], q["question"], papers, k, [], Timings())
        answer = await services.asker._answer(q["question"], hits, papers, []) if answer_it else Answer(answered=False)
        asked += 1
        passages += len(hits)
        chars += sum(len(h.text) for h in hits)
        expect = {ids.get(k, k) for k in q.get("expect") or []}
        cited = {p.citation.paper_id for p in answer.parts if p.citation}
        sentences += len(answer.parts)
        sentences_ok += sum(not p.flags and p.citation is not None for p in answer.parts)
        tag = f"{q['case']} · {q['question'][:70]}"
        if q.get("answerable", True):
            answerable += 1
            hit = bool(expect & {h.paper_id for h in hits})
            found += hit
            ok = answer.answered and bool(expect & cited)
            right += ok
            text = " ".join(p.text for p in answer.parts)
            if q.get("mentions"):
                with_facts += 1
                seen = any(h.paper_id in expect and mentioned(h.text, q["mentions"]) for h in hits)
                stated = ok and mentioned(text, q["mentions"])
                evidence += seen
                facts += stated
                if not seen:
                    details.append(f"FACT NOT SENT · {tag} · {len(hits)} passages, none of the expected papers' "
                                   f"has {q['mentions']}")
                elif not stated:
                    details.append(f"FACT MISSED · {tag} → {text[:160]}")
            if not hit:
                details.append(f"NOT RETRIEVED · {tag}")
            elif not ok:
                details.append(f"WRONG/NO ANSWER · {tag} → answered={answer.answered}, cited "
                               f"{sorted(papers[c][1] for c in cited)}")
        else:
            unanswerable += 1
            declined += not answer.answered
            if answer.answered:
                details.append(f"GUESSED · {tag} → {' '.join(p.text for p in answer.parts)[:120]}")
        details += [f"FLAG · {tag} · {f}" for p in answer.parts for f in p.flags]
    share = lambda a, b: a / b if b else 0.0                       # noqa: E731
    return {"questions": float(answerable + unanswerable), "retrieval_recall": share(found, answerable),
            "answered_correctly": share(right, answerable), "declined_correctly": share(declined, unanswerable),
            "evidence_recall": share(evidence, with_facts), "facts_correct": share(facts, with_facts),
            "quotes_ok": share(sentences_ok, sentences), "sentences_per_answer": share(sentences, answerable + unanswerable),
            "passages_per_question": share(passages, asked), "chars_per_question": share(chars, asked)}, details


@suite("ask-agent")
async def ask_agent(cases: list[EvalCase], services: Services) -> SuiteResult:
    """The same gold questions, answered by the research agent (Ask -> Agent) instead of one search + answer.
    Compare with `run ask`: does deciding its own searches keep (or raise) quality, and at what cost?"""
    if services.asker is None:
        raise ValueError("the ask-agent suite needs the ask service")
    gold = (read_yaml(ASK) or {}).get("questions", [])
    by_name = {c.name: c for c in cases}
    found = answerable = right = unanswerable = declined = sentences = sentences_ok = 0
    steps = tools = answers = first_try = 0
    details = []
    for q in gold:
        case = by_name.get(q["case"])
        if case is None:
            continue
        ids = db_ids(case)
        papers = {ids[p.key]: (i, p.label) for i, p in enumerate(case.papers, start=1)}
        cards = {ids[p.key]: " · ".join(b for b in (p.label, p.paper.title, p.study_type.replace("_", " "),
                                                    str(p.paper.year) if p.paper.year else None) if b)
                 for p in case.papers}
        answer = None
        async for event, data in services.asker.agent.run(q["question"], papers, cards):
            if event == "result":
                answer = data
        seen = {p.citation.paper_id for p in answer.parts if p.citation}
        run_steps = answer.steps
        steps += len(run_steps)
        tools += sum(s.action in ("search", "read_section") for s in run_steps)
        n_answers = sum(s.action == "answer" for s in run_steps)
        answers += n_answers
        checks = [s for s in run_steps if s.action == "check"]
        first_try += bool(checks) and "✓" in checks[0].result
        expect = {ids.get(k, k) for k in q.get("expect") or []}
        sentences += len(answer.parts)
        sentences_ok += sum(not p.flags and p.citation is not None for p in answer.parts)
        tag = f"{q['case']} · {q['question'][:70]}"
        trace = " → ".join(f"{s.action}({s.input})" if s.input else s.action for s in run_steps)
        details.append(f"STEPS · {tag} · {trace}")
        if q.get("answerable", True):
            answerable += 1
            found += bool(expect & seen) or not expect
            ok = answer.answered and bool(expect & seen)
            right += ok
            if not ok:
                details.append(f"WRONG/NO ANSWER · {tag} → answered={answer.answered}, cited "
                               f"{sorted(papers[c][1] for c in seen)}")
        else:
            unanswerable += 1
            declined += not answer.answered
            if answer.answered:
                details.append(f"GUESSED · {tag} → {' '.join(p.text for p in answer.parts)[:120]}")
        details += [f"FLAG · {tag} · {f}" for p in answer.parts for f in p.flags]
    total = answerable + unanswerable
    share = lambda a, b: a / b if b else 0.0                       # noqa: E731
    return {"questions": float(total), "cited_expected": share(found, answerable),
            "answered_correctly": share(right, answerable), "declined_correctly": share(declined, unanswerable),
            "quotes_ok": share(sentences_ok, sentences), "sentences_per_answer": share(sentences, total),
            "steps_per_question": share(steps, total), "searches_per_question": share(tools, total),
            "answers_per_question": share(answers, total), "passed_first_try": share(first_try, total)}, details


# ---------- multi-part questions (2026-11-26): where an agent that plans its own searches should help ----------

MULTI = GOLD_DIR / "ask_multipart.yaml"


def multipart_gold() -> list[dict]:
    data = read_yaml(MULTI) or {}
    if not data.get("reviewed"):
        raise ValueError(f"{MULTI.name} is not reviewed yet (check the answers, then set reviewed: true)")
    return data.get("questions", [])


def mentioned(text: str, options: list[str]) -> bool:
    """Any option is in the text. A plain option: case and spaces ignored ("5 g/d" matches "5g"). An option
    starting with "re:" is a regex (case ignored), for meanings worded many ways: measured 26 Nov, plain words
    marked right answers wrong ("no MEAN changes" missed "no change"). Keep regexes short and test them."""
    low, squeezed = text.lower(), "".join(text.lower().split())
    for o in options:
        if o.startswith("re:"):
            if re.search(o[3:], text, re.IGNORECASE):
                return True
        elif o.lower() in low or "".join(o.lower().split()) in squeezed:
            return True
    return False


def score_parts(q: dict, answer, ids: dict[int, int]) -> tuple[bool, int, list[str]]:
    """(correct, parts covered, what was missed). A part is covered when the answer cites one of its papers AND
    mentions one of its words. `partly` questions must also say what the papers don't cover (answer.missing); there,
    answered=false is expected (measured 26 Nov: requiring answered=true marked correct answers wrong)."""
    cited = {p.citation.paper_id for p in answer.parts if p.citation}
    text = " ".join(p.text for p in answer.parts)
    mentions = q.get("mentions") or [[] for _ in q["parts"]]
    covered, missed = 0, []
    for n, (group, words) in enumerate(zip(q["parts"], mentions), start=1):
        paper_ok = bool({ids.get(k, k) for k in group} & cited)
        words_ok = not words or mentioned(text, words)
        covered += paper_ok and words_ok
        if not paper_ok:
            missed.append(f"part {n}: paper not cited")
        elif not words_ok:
            missed.append(f"part {n}: cited, but none of {words} in the answer")
    said_missing = bool(answer.missing)
    if q.get("partly") and not said_missing:
        missed.append("did not say what the papers don't cover (guessed or ignored it)")
    if q.get("partly"):         # answered=false is RIGHT here (a part is missing): judge the parts + the gap
        correct = covered == len(q["parts"]) and said_missing
    else:
        correct = answer.answered and covered == len(q["parts"])
    return correct, covered, missed


async def _multi(cases: list[EvalCase], services: Services, use_agent: bool) -> SuiteResult:
    if services.asker is None:
        raise ValueError("this suite needs the ask service")
    by_name = {c.name: c for c in cases}
    total = right = parts = covered = sentences = sentences_ok = steps = tools = first_try = 0
    details = []
    for q in multipart_gold():
        case = by_name.get(q["case"])
        if case is None:
            continue
        ids = db_ids(case)
        papers = {ids[p.key]: (i, p.label) for i, p in enumerate(case.papers, start=1)}
        if use_agent:
            cards = {ids[p.key]: " · ".join(b for b in (p.label, p.paper.title, p.study_type.replace("_", " "),
                                                        str(p.paper.year) if p.paper.year else None) if b)
                     for p in case.papers}
            answer = None
            async for event, data in services.asker.agent.run(q["question"], papers, cards):
                if event == "result":
                    answer = data
            steps += len(answer.steps)
            tools += sum(s.action in ("search", "read_section") for s in answer.steps)
            checks = [s for s in answer.steps if s.action == "check"]
            first_try += bool(checks) and "✓" in checks[0].result
        else:                                  # the app's own search: part by part for a two-part question
            hits = await services.asker._search(q["question"], q["question"], papers, 8, [], Timings())
            answer = await services.asker._answer(q["question"], hits, papers, [])
        ok, got, missed = score_parts(q, answer, ids)
        total += 1
        right += ok
        parts += len(q["parts"])
        covered += got
        sentences += len(answer.parts)
        sentences_ok += sum(not p.flags and p.citation is not None for p in answer.parts)
        tag = f"{q['case']} · {q['question'][:70]}"
        trace = (" · " + " → ".join(f"{s.action}({s.input})" if s.input else s.action for s in answer.steps)
                 if use_agent else "")
        details.append(f"{'OK' if ok else 'MISSED'} · {tag} · {got}/{len(q['parts'])} parts"
                       + (f" · {'; '.join(missed)}" if missed else "") + trace)
        details.append(f"ANSWER · {tag} → {' '.join(p.text for p in answer.parts)}"
                       + (f" (not covered: {answer.missing})" if answer.missing else ""))
        details.append("RAW · " + answer.model_dump_json(include={"parts", "answered", "missing", "steps"}))
        details += [f"FLAG · {tag} · {f}" for p in answer.parts for f in p.flags]
    share = lambda a, b: a / b if b else 0.0                       # noqa: E731
    metrics = {"questions": float(total), "all_parts_correct": share(right, total), "parts_covered": share(covered, parts),
               "quotes_ok": share(sentences_ok, sentences), "sentences_per_answer": share(sentences, total)}
    if use_agent:
        metrics |= {"steps_per_question": share(steps, total), "searches_per_question": share(tools, total),
                    "passed_first_try": share(first_try, total)}
    return metrics, details


@suite("ask-multi")
async def ask_multi(cases: list[EvalCase], services: Services) -> SuiteResult:
    """Multi-part questions, normal Ask (one search, Short answer): does it cover EVERY part?"""
    return await _multi(cases, services, use_agent=False)


@suite("ask-agent-multi")
async def ask_agent_multi(cases: list[EvalCase], services: Services) -> SuiteResult:
    """The same multi-part questions, answered by the research agent."""
    return await _multi(cases, services, use_agent=True)
