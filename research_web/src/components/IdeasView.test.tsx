// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ResearchIdea, ResearchReport, TopicIdeas } from "../api/types";
import { IdeasView } from "./IdeasView";

const idea: ResearchIdea = {
  title: "Caffeine in female cyclists", question: "Does caffeine improve time-trial performance in female cyclists?",
  kind: "new_population", based_on: ["G1", "F1"], population: "trained female cyclists", intervention: "3 mg/kg caffeine",
  comparison: "placebo", outcomes: ["20-km time trial"], design: "crossover_trial",
  why: "Four of five studies included only men (G1).", search_query: "caffeine female cyclists time trial",
  possibly_done: true, novelty_checked: true, flags: [],
  similar: [{ title: "Caffeine gum in male and female cyclists", year: 2014, url: "https://doi.org/10.1/x", similarity: 7.5, in_topic: false }],
  guide: {
    design_label: "Randomised crossover trial", reporting_guideline: "CONSORT (crossover extension)",
    steps: [{ title: "Recruit", detail: "Recruit trained female cyclists; each person tries both conditions." }],
    from_papers: ["2 linked studies: 2 randomized trial."], outcomes_measured: ["time trial (Smith, 2020)"],
    report_checklist: ["Report effect sizes: none of 9 studies here did."], reading: [11],
    sample_size: { note: "None of these papers reports an effect size.", per_group: null, total: null },
  },
};

const ideas: TopicIdeas = {
  version: "ideas-1", created_at: "2026-12-04T10:00:00Z", dropped: 1, flags: ["1 near-duplicate idea(s) merged"], ideas: [idea],
  evidence: [{ id: "G1", kind: "gap", text: "4 of 5 studies included only men.", papers: [] },
             { id: "F1", kind: "future_work", text: "(Smith, 2020) suggests: \"Future studies should test women.\"", papers: [11] }],
};

function report(withIdeas: boolean): ResearchReport {
  return {
    topic_id: 7, topic: "caffeine", field_family: "biomedical", sources_used: [], counts: {}, timings_s: {}, warnings: [],
    plan: { field: "sport", is_biomedical: true, is_cs_math_physics: false, research_brief: "b", queries: ["q"] },
    papers: [{ rank: 2, paper_id: 11, in_text: "(Smith, 2020)" } as ResearchReport["papers"][number]],
    connections: [], gaps: { n_papers: 1, gaps: ["4 of 5 studies included only men."], papers_with_limitations: 0 },
    ideas: withIdeas ? ideas : null,
  } as ResearchReport;
}

function backend() {
  const calls: string[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    calls.push(`${init?.method ?? "GET"} ${url}${init?.body ? ` ${init.body}` : ""}`);
    const body = url === "/api/jobs" ? [] : { id: 1, kind: "ideas", params: { topic_id: 7 }, status: "queued", created_at: "x" };
    return new Response(JSON.stringify(body), { status: 200, headers: { "content-type": "application/json" } });
  }));
  return calls;
}

function show(r: ResearchReport, onOpen = vi.fn(), onWrite = vi.fn()) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><IdeasView report={r} onOpen={onOpen} onWrite={onWrite} /></QueryClientProvider>);
  return { onOpen, onWrite };
}

afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

describe("IdeasView", () => {
  it("offers to suggest ideas and queues a job", async () => {
    const calls = backend();
    show(report(false));
    fireEvent.click(screen.getByRole("button", { name: /Suggest research ideas/ }));
    await waitFor(() => expect(calls).toContain('POST /api/topics/7/ideas {"refresh":false}'));
  });

  it("shows an idea with its evidence, close work and guide, and hands it to Write", async () => {
    backend();
    const { onOpen, onWrite } = show(report(true));
    expect(screen.getByText("Caffeine in female cyclists")).toBeTruthy();
    expect(screen.getAllByText("4 of 5 studies included only men.").length).toBeGreaterThan(0);   // its evidence G1
    expect(screen.getByText(/Close published work found/)).toBeTruthy();
    expect(screen.getByRole("link", { name: "Caffeine gum in male and female cyclists" })).toBeTruthy();
    expect(screen.getByText(/report with CONSORT/)).toBeTruthy();
    expect(screen.getByText(/What the checks changed \(1 idea removed\)/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Smith, 2020" }));
    expect(onOpen).toHaveBeenCalledWith(2);
    fireEvent.click(screen.getByRole("button", { name: /Write as a proposal/ }));
    expect(onWrite).toHaveBeenCalledWith(idea.question);
  });

  it("asks for an analysis first", () => {
    backend();
    show({ ...report(false), gaps: null, connections: [] });
    expect(screen.getByText("Not analysed yet")).toBeTruthy();
  });
});
