// Where "prepare for questions" is, read from a job's progress lines (pure, so it is tested without a browser).
// The lines are written by the backend's IndexService.index and JobService._prepare:
//   "preparing 9 papers for questions (412 passages)..."   the papers are split into passages
//   "embedded 120 of 412 passages..."                      after each group of passages is indexed
//   "ready for questions"                                  done

export type PrepareStage = "research" | "split" | "index" | "ready";

export type PrepareProgress = {
  stage: PrepareStage;           // the stage running now
  papers: number | null;         // papers being prepared (known once split)
  passages: number | null;       // passages in all (known once split)
  indexed: number | null;        // passages indexed so far (known after the first group)
};

const SPLIT = /preparing (\d+) papers? for questions \((\d+) passages?\)/i;
const INDEXED = /embedded (\d+) of (\d+) passages?/i;

/** The stage and numbers of preparing, from the progress lines of the job doing it. `research`: the job is a
 *  research run that has not reached preparing yet (an index job starts at the split). */
export function prepareProgress(messages: string[], kind: string): PrepareProgress {
  const out: PrepareProgress = { stage: kind === "index" ? "split" : "research", papers: null, passages: null, indexed: null };
  for (const message of messages) {
    const split = SPLIT.exec(message);
    const indexed = INDEXED.exec(message);
    if (split) Object.assign(out, { stage: "index", papers: Number(split[1]), passages: Number(split[2]) });
    else if (indexed) Object.assign(out, { stage: "index", indexed: Number(indexed[1]), passages: Number(indexed[2]) });
    else if (/^ready for questions/i.test(message)) out.stage = "ready";
  }
  return out;
}
