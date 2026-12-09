"""
Eval command line (milestone 6).

    python -m app.evals freeze 119 triceps        save topic 119's papers (+ full text) as a fixed test case
    python -m app.evals cases                     list frozen cases
    python -m app.evals restore                   put the cases' papers + passages back after a database rebuild
    python -m app.evals run smoke                 run a suite on all cases -> scorecard in evals/results/
    python -m app.evals run smoke --cases triceps
    python -m app.evals run stability [--runs 3]  same input N times: what changes? (no labels needed)
    python -m app.evals run grounding             independent judge: do quotes support the claims? (+ planted errors)
    python -m app.evals label <items.yaml>        make evals/gold/judge_check.yaml for you to label
    python -m app.evals run judge-check           how often does the judge agree with your labels?
    python -m app.evals prefill appraisal         make evals/gold/appraisal.yaml (AI facts + hints) for you to check
    python -m app.evals run appraisal             AI's quality facts vs your gold: accuracy, false/missed ✓, trust
    python -m app.evals freeze 119 triceps --force   re-freeze (cases now also keep the screened candidates)
    python -m app.evals prefill screening         make evals/gold/screening.yaml (AI's buckets) for you to check
    python -m app.evals run screening             current screening vs your buckets: missed relevant papers
    python -m app.evals prefill recall creatine   make evals/gold/recall_creatine.yaml from the reviews' references
    python -m app.evals run search-recall         LIVE search: where are the experts' studies lost? per source
    python -m app.evals prefill connections       make evals/gold/connections.yaml (frozen claims + AI's groups)
    python -m app.evals run connections --runs 3  connection step vs your groups: links, groups, stances
    python -m app.evals run synthesis-one-call --runs 3   connections + gap write-up: 2 calls vs 1 (same gold)
    python -m app.evals run ask                   questions over papers: retrieval, answers, declines, quotes (7.7)
    python -m app.evals run ask-agent             the same questions, answered by the research agent (compare)
    python -m app.evals run ask-multi             multi-part questions (gold/ask_multipart.yaml): every part covered?
    python -m app.evals run ask-agent-multi       the same, answered by the research agent
    python -m app.evals run reading               summary + analysis (2 calls) vs one reading (1 call), same texts
    python -m app.evals run draft [--depth quick|deep] [--length short|medium|long|full] [--type literature_review]
                                                  write real drafts from the topics in evals/gold/draft_topics.yaml:
                                                  cost per stage, grounding, coverage, judge (draft_eval.py)
    python -m app.evals run support-check         local NLI model vs your judge-check labels + planted errors (no LLM)
    python -m app.evals run ideas                 research ideas from the draft topics: grounded in real evidence?
    python -m app.evals run ideas-retro           "time travel": ideas from the papers up to a year vs research
                                                  published after it, against an ungrounded baseline (ideas_eval.py)
    python -m app.evals run ideas-backtest [--cutoff 2017] [--horizon 5] [--max-ideas 5] [--no-judge] [--no-ungrounded] [--budget 20]
                                                  ideas from OpenAlex papers up to a cutoff vs papers published later,
                                                  against a code baseline (gold/ideas_backtest.yaml, ideas_backtest.py)
    python -m app.evals compare A.json B.json     what changed between two runs
    python -m app.evals review-cases [--refresh]  build the recall cases in evals/gold/review_cases.yaml (OpenAlex only)
    python -m app.evals run search-recall --split dev|holdout|all   dev (default) = cases you may tune on;
                                                  holdout = test cases: run them on purpose, never tune on them

Evals cost tokens and take minutes, so they are run on purpose (before and after a change),
not as part of pytest.
"""

import argparse
import asyncio
import sys
from pathlib import Path

from app.common.logging import setup_logging
from app.config import get_settings
from app.dependencies import (close_resources, get_analysis_service, get_ask_service, get_connection_service, get_current_user_id,
                              get_draft_pipeline, get_reading_service, get_summary_service, get_abstract_filler,
                              get_discovery_service, get_judge_gateway, get_research_service, get_screening_service,
                              get_source_clients, get_idea_service, get_idea_backtester)
from app.domain.errors import NotFoundError
from app.domain.schemas import DraftBrief
from app.evals import (appraisal, ask_eval, connections_eval, draft_eval, grounding, reading_eval, recall,  # noqa: F401
                       screening_eval, stability)
from app.evals import support_eval  # noqa: F401  (registers the support-check suite)
from app.evals import ideas_eval  # noqa: F401  (registers the ideas + ideas-retro suites)
from app.evals import ideas_backtest  # (registers the ideas-backtest suite)
from app.evals import reading_batch_eval  # noqa: F401  (registers the reading-batch suite, Read v2)
from app.evals import synthesis_call_eval  # noqa: F401  (registers the synthesis-one-call suite)
from app.evals.connections_eval import prefill_connections
from app.evals.appraisal import prefill as prefill_appraisal
from app.evals.recall import prefill_recall
from app.evals.screening_eval import prefill_screening
from app.evals.cases import (SPLITS, build_review_case, choose_cases, freeze, holdout_banner, list_cases, load_case,
                             load_review_specs)
from app.evals.labels import make_label_file
from app.evals.runner import SUITES, Services, run_suite
from app.evals.scorecard import compare, load_scorecard, render_scorecard, save_scorecard


def main() -> None:
    setup_logging(get_settings().log_level)
    parser = argparse.ArgumentParser(prog="app.evals")
    sub = parser.add_subparsers(dest="command", required=True)
    f = sub.add_parser("freeze", help="save a researched topic's papers as a fixed eval case")
    f.add_argument("topic_id", type=int)
    f.add_argument("name", help="short case name, e.g. triceps")
    f.add_argument("--force", action="store_true", help="replace an existing case (gold files refer to cases)")
    sub.add_parser("cases", help="list frozen cases")
    rc = sub.add_parser("review-cases", help="build recall cases from systematic reviews (evals/gold/review_cases.yaml)")
    rc.add_argument("--refresh", action="store_true", help="fetch OpenAlex again instead of the cached responses")
    rc.add_argument("--cases", nargs="+", default=None, help="case names (default: every spec)")
    rs = sub.add_parser("restore", help="put frozen cases' papers + passages back into the database (after a rebuild)")
    rs.add_argument("--cases", nargs="+", default=None, help="case names (default: all)")
    r = sub.add_parser("run", help="run an eval suite and save a scorecard")
    r.add_argument("suite", help=f"one of: {', '.join(sorted(SUITES))}")
    r.add_argument("--cases", nargs="+", default=None, help="case names (default: all)")
    r.add_argument("--runs", type=int, default=3, help="repetitions for suites that repeat (stability)")
    r.add_argument("--replan", action="store_true", help="search-recall: plan again instead of the stored plan")
    r.add_argument("--split", choices=SPLITS, default="dev",
                   help="dev (default): cases you may tune on · holdout: test cases, never tune on them · all")
    r.add_argument("--k", type=int, default=None, help="ask: passages per answer (default: the Short answer's 8)")
    r.add_argument("--depth", choices=["quick", "deep"], default="quick", help="draft: quick, or deep (perspectives)")
    r.add_argument("--length", choices=["short", "medium", "long", "full"], default="short",
                   help="draft: length (full = a ~8,000-word paper draft with marked ideas)")
    r.add_argument("--type", dest="draft_type", default="literature_review",
                   choices=["literature_review", "explainer", "research_proposal", "policy_brief"], help="draft: type")
    r.add_argument("--cutoff", type=int, default=None, help="ideas-backtest: cutoff year for every case")
    r.add_argument("--horizon", type=int, default=None, help="ideas-backtest: years after the cutoff searched")
    r.add_argument("--max-ideas", type=int, default=5, help="ideas-backtest: ideas asked for per case (at most 6)")
    r.add_argument("--no-judge", action="store_true", help="ideas-backtest: no LLM judge (local cross-encoder line)")
    r.add_argument("--no-ungrounded", action="store_true",
                   help="ideas-backtest: skip the no-evidence LLM arm (saves 1 call per case)")
    r.add_argument("--budget", type=int, default=20, help="ideas-backtest: at most this many LLM calls in the run")
    c = sub.add_parser("compare", help="compare two scorecards (JSON files)")
    c.add_argument("old")
    c.add_argument("new")
    lb = sub.add_parser("label", help="make the file of judged items for YOU to label (judge check)")
    lb.add_argument("items", help="an items file from a grounding run (evals/results/<run>-grounding-items.yaml)")
    lb.add_argument("--sample", type=int, default=30, help="how many items to label")
    lb.add_argument("--force", action="store_true", help="replace an existing label file (loses its labels!)")
    pf = sub.add_parser("prefill", help="make a pre-filled gold file for YOU to check")
    pf.add_argument("what", choices=["appraisal", "screening", "recall", "connections"])
    pf.add_argument("case", nargs="?", help="for recall: the case whose reviews' references become the gold")
    pf.add_argument("--cases", nargs="+", default=None, help="case names (default: all)")
    pf.add_argument("--force", action="store_true", help="replace an existing gold file (loses its labels!)")
    asyncio.run(run(parser.parse_args()))


async def run(args: argparse.Namespace) -> None:
    try:
        if args.command == "freeze":
            try:
                case = await freeze(get_research_service(), args.topic_id, args.name, await get_current_user_id(),
                                    force=args.force)
            except (NotFoundError, FileExistsError) as e:
                sys.exit(f"error: {e}")
            full = sum(bool(p.sections) for p in case.papers)
            print(f"froze '{case.name}': topic #{case.topic_id} \"{case.topic}\" · {len(case.papers)} papers "
                  f"({full} with full text) · {len(case.candidates)} screened candidates")
        elif args.command == "restore":
            from app.dependencies import get_embedder, get_index_service
            from app.evals.restore import restore_case
            from app.repositories.session import session_scope
            version = get_index_service().version
            for name in args.cases or list_cases():
                case = load_case(name)
                print(f"restoring '{name}' ({len(case.papers)} papers)...")
                r = await restore_case(case, session_scope, get_embedder(), version)
                print(f"restored '{name}': {r.papers} papers · {r.embedded} passages embedded · "
                      f"{r.reused_passages} papers already had passages"
                      + (f" · NO TEXT: {', '.join(r.empty)}" if r.empty else ""))
        elif args.command == "cases":
            for name in list_cases() or ["(none yet: python -m app.evals freeze <topic id> <name>)"]:
                try:
                    case = load_case(name)
                except (FileNotFoundError, ValueError):
                    print(name)
                    continue
                kind = "recall-only" if case.recall_only else f"{len(case.papers)} papers"
                print(f"{name:12} {'HOLDOUT' if case.holdout else 'dev':8} {kind:12} {case.field or case.field_family}"
                      f" · {case.topic}")
        elif args.command == "review-cases":
            specs = [s for s in load_review_specs() if not args.cases or s.name in args.cases]
            for spec in specs:
                case, gold = await build_review_case(spec, refresh=args.refresh)
                n = sum(g["include"] for g in gold)
                print(f"{spec.name:12} {'HOLDOUT' if spec.holdout else 'dev':8} gold {n:3} of {len(gold)} references"
                      f" · {len(case.leakage)} kept out (review + citing) · \"{spec.query}\"")
        elif args.command == "run":
            if args.suite not in SUITES:
                sys.exit(f"error: unknown suite '{args.suite}' (known: {', '.join(sorted(SUITES))})")
            names = args.cases or list_cases()
            topic_suite = args.suite in ("draft", "ideas", "ideas-retro")    # researched topics, not case files
            backtest = args.suite == "ideas-backtest"                       # its own gold file, no case files
            if not names and not topic_suite and not backtest:
                sys.exit("error: no frozen cases (python -m app.evals freeze <topic id> <name>)")
            try:
                if backtest:
                    cases, notes = ideas_backtest.backtest_cases(args.cases, args.split), []
                elif topic_suite:               # drafts/ideas need researched topics, not frozen case files
                    cases, notes = draft_eval.draft_cases(args.cases), []
                else:
                    cases, notes = choose_cases([load_case(n) for n in names], args.split, named=bool(args.cases),
                                                suite=args.suite)
            except (FileNotFoundError, ValueError) as e:
                sys.exit(f"error: {e}")
            for note in notes:
                print(f"note: {note}")
            if not cases:
                sys.exit(f"error: no case left for '{args.suite}' in the '{args.split}' split")
            services = Services(analysis=get_analysis_service(), connection=get_connection_service(),
                                runs=max(1, args.runs), judge=get_judge_gateway(),
                                screener=get_screening_service(), discovery=get_discovery_service(),
                                replan=args.replan, asker=get_ask_service(), ask_k=args.k,
                                summarizer=get_summary_service(), reader=get_reading_service(),
                                abstracts=get_abstract_filler(store=False))
            if args.suite == "draft":
                services.drafter, services.user_id = get_draft_pipeline(), await get_current_user_id()
                services.draft_brief = DraftBrief(type=args.draft_type, length=args.length, depth=args.depth)
            if args.suite in ("ideas", "ideas-retro"):
                services.ideas, services.user_id = get_idea_service(), await get_current_user_id()
            if backtest:
                services.backtester = get_idea_backtester()
                services.backtest = ideas_backtest.BacktestOptions(
                    cutoff=args.cutoff, horizon=args.horizon, max_ideas=min(6, max(1, args.max_ideas)),
                    judge=not args.no_judge, ungrounded=not args.no_ungrounded,
                    budget=max(0, args.budget))
            try:
                card = await run_suite(args.suite, cases, services)
            except (FileNotFoundError, ValueError) as e:      # e.g. labels missing or unfinished
                sys.exit(f"error: {e}")
            banner = holdout_banner(cases)
            if banner:
                card.details.insert(0, banner)
            json_path, md_path = save_scorecard(card)
            print(render_scorecard(card))
            print(f"Saved: {md_path}\n       {json_path}")
        elif args.command == "compare":
            print(compare(load_scorecard(args.old), load_scorecard(args.new)))
        elif args.command == "prefill":
            try:
                if args.what == "recall":
                    if not args.case:
                        sys.exit("error: name the case, e.g. python -m app.evals prefill recall creatine")
                    path, n, marked = await prefill_recall(load_case(args.case), get_source_clients()["openalex"],
                                                           force=args.force)
                    print(f"wrote {n} references ({marked} pre-marked include: true) to {path}\nConfirm the "
                          f"`include:` marks, set `reviewed: true`, then run: python -m app.evals run search-recall")
                    return
                cases = [load_case(n) for n in (args.cases or list_cases())]
                if args.what == "connections":
                    path, n = await prefill_connections(
                        cases, Services(analysis=None, connection=get_connection_service()), force=args.force)
                    print(f"wrote {n} proposed groups to {path}\nCorrect the groups, set `reviewed: true` per case, "
                          f"then run: python -m app.evals run connections --runs 3")
                    return
                if args.what == "screening":
                    path, n = prefill_screening(cases, force=args.force)
                    print(f"wrote {n} screened papers to {path}\nCorrect the `gold:` buckets, set `reviewed: true` "
                          f"per case, then run: python -m app.evals run screening")
                    return
                path, n = await prefill_appraisal(cases, Services(analysis=get_analysis_service()), force=args.force)
            except (FileExistsError, FileNotFoundError, ValueError) as e:
                sys.exit(f"error: {e}")
            print(f"wrote {n} papers to {path}\nFor each paper: correct any wrong `gold:` values, set "
                  f"`reviewed: true`, then run: python -m app.evals run appraisal")
        elif args.command == "label":
            try:
                path, n = make_label_file(Path(args.items), sample=args.sample, force=args.force)
            except FileExistsError as e:
                sys.exit(f"error: {e}")
            print(f"wrote {n} items to {path}\nOpen it, set `human:` for each item, then run: "
                  f"python -m app.evals run judge-check")
    finally:
        await close_resources()


if __name__ == "__main__":
    main()
