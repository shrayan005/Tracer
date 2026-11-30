// One check for "still working", shared by jobs and uploads (both use queued -> running -> done/ready/failed).

/** True while a job (or an upload's reading job) is queued or running. */
export const isActive = (item: { status: string }): boolean => item.status === "queued" || item.status === "running";

/** A job pushed by a stream, put into a cached job list (newest first): replaces its old copy, or is added. */
export function withJob<T extends { id: number }>(list: T[] | undefined, job: T): T[] | undefined {
  if (!list) return list;                                       // not loaded yet: its first fetch will have it
  return list.some((j) => j.id === job.id)
    ? list.map((j) => (j.id === job.id ? job : j))
    : [job, ...list].sort((a, b) => b.id - a.id);
}

/** How often the job list is asked again: every 2 s while a run (research, analysis, draft ...) is active.
 *  PDFs being read are followed by the Uploads stream, which writes into the list itself; while no such stream
 *  is open (another page) the list is asked only every 15 s, just to keep the sidebar's spinners honest. */
export function jobsPollMs(jobs: { kind: string; status: string }[] | undefined, uploadsStreamed: boolean): number | false {
  const active = (jobs ?? []).filter(isActive);
  if (active.some((j) => j.kind !== "upload")) return 2000;
  if (active.length) return uploadsStreamed ? false : 15_000;
  return false;
}
