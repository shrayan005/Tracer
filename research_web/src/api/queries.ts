// Every server call the UI makes, as TanStack Query hooks. The query cache makes revisiting a page
// instant; job lists poll ONLY while something is running (PDFs being read: one stream instead, useUploads).
import { type QueryClient, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { isActive, jobsPollMs, withJob } from "../lib/status";
import { llmPollMs } from "../lib/llmStatus";
import { forgetOpenTopics } from "../lib/openTopics";
import { api, post, postStream } from "./client";
import type { AdminAction, AdminJob, AdminMe, AdminOverview, AdminUser, AdminUserDetail, AskResult, AuthProviders, ChatInfo, CitationLinks, CodeChallenge, ConnectedApp, StreamEvent, JobDetails, JobInfo, JobTimeline, LlmProviderStatus, Notice, Readiness, ResearchReport, SearchHit, TopicSummary, UploadInfo,
  UsageInfo, UserInfo, DayUsage, PurposeSpend, ActionCosts } from "./types";
import { isChallenge } from "../lib/auth";
import type { DraftBrief, DraftInfo, DraftOutline, DraftSummary, ReviseRequest } from "./draftTypes";
import { isBusy } from "../lib/draft";

export const keys = {
  me: ["me"] as const,
  topics: ["topics"] as const,
  topic: (id: number) => ["topic", id] as const,
  jobs: ["jobs"] as const,
};

export { isActive };

export function useMe() {
  return useQuery({ queryKey: keys.me, queryFn: () => api<UserInfo>("/api/auth/me"), retry: false });
}

export function useTopics() {
  return useQuery({ queryKey: keys.topics, queryFn: () => api<TopicSummary[]>("/api/topics") });
}

/** How many Uploads streams are connected right now (see useUploads): while one is, it writes the PDFs' jobs
 *  into the job list itself, so the list needn't be asked again for them. */
let uploadStreams = 0;

export function useJobs() {
  return useQuery({
    queryKey: keys.jobs,
    queryFn: () => api<JobInfo[]>("/api/jobs"),
    refetchInterval: (query) => jobsPollMs(query.state.data, uploadStreams > 0),
  });
}

/** When ANY run finishes (wherever you are in the app): refresh the topic list, your usage, and the topic
 *  it made or analysed, so new results simply appear. Used once, in the layout. */
export function useRefreshWhenJobsFinish() {
  const jobs = useJobs();
  const client = useQueryClient();
  const active = useRef(new Set<number>());
  useEffect(() => {
    if (!jobs.data) return;
    const now = new Set(jobs.data.filter(isActive).map((j) => j.id));
    for (const id of active.current) {
      if (now.has(id)) continue;
      const job = jobs.data.find((j) => j.id === id);
      client.invalidateQueries({ queryKey: keys.topics });
      client.invalidateQueries({ queryKey: ["usage"] });
      client.invalidateQueries({ queryKey: ["job", id] });
      client.invalidateQueries({ queryKey: ["readiness"] });         // an "index" job prepares a topic
      client.invalidateQueries({ queryKey: ["uploads"] });           // an "upload" job read a PDF
      if (job?.kind === "draft") {                     // a draft was outlined or written
        client.invalidateQueries({ queryKey: ["drafts"] });
        client.invalidateQueries({ queryKey: ["draft"] });
      }
      if (job?.topic_id) client.invalidateQueries({ queryKey: keys.topic(job.topic_id) });
    }
    active.current = now;
  }, [jobs.data, client]);
}

/** One job, followed LIVE while it is queued or running (SSE step 6): the server pushes every change down
 *  /api/jobs/{id}/events. The stream opens only once the job is KNOWN to be active (a finished job needs none);
 *  whenever it is not connected (connecting, reconnecting, gave up) the job is asked for every 1.5 s instead. */
export function useJob(id: number | null) {
  const client = useQueryClient();
  const enabled = id !== null && Number.isFinite(id);
  const [streaming, setStreaming] = useState(false);
  const query = useQuery({
    queryKey: ["job", id],
    queryFn: () => api<JobInfo>(`/api/jobs/${id}`),
    enabled,
    refetchInterval: (q) => (streaming || (q.state.data && !isActive(q.state.data)) ? false : 1500),
  });
  const live = !!query.data && isActive(query.data);
  useEffect(() => {
    if (!enabled || !live || typeof EventSource === "undefined") return;
    // a GET with the login cookie: the browser's own EventSource works, and reconnects by itself when the
    // server ends a stream (it does every minute, see jobs_controller.py)
    const source = new EventSource(`/api/jobs/${id}/events`);
    source.onopen = () => setStreaming(true);
    source.onerror = () => setStreaming(false);           // reconnecting or gave up: poll until it is back
    source.addEventListener("job", (event) => {
      const job = JSON.parse((event as MessageEvent).data) as JobInfo;
      client.setQueryData(["job", id], job);
      if (!isActive(job)) {
        source.close();                                       // done or failed: nothing more will come
        setStreaming(false);
        client.invalidateQueries({ queryKey: keys.jobs });    // the job list (and what it refreshes) at once
      }
    });
    return () => { source.close(); setStreaming(false); };
  }, [id, enabled, live, client]);
  return query;
}

export function useUsage() {
  // every minute too: a provider that starts failing (free tier used up) shows while a job still runs
  return useQuery({ queryKey: ["usage"], queryFn: () => api<UsageInfo>("/api/usage"), refetchInterval: 60_000 });
}

/** Each AI provider: ok, or blocked by the backend's circuit breaker (daily / per-minute limit, rejected key or
 *  model) and when it is free again. Reads Redis only on the server, so polling costs no LLM call. Every 30 s
 *  (sooner when a block is about to end); react-query pauses the polling while the browser tab is hidden. */
export function useLlmStatus() {
  return useQuery({
    queryKey: ["llm-status"],
    queryFn: () => api<LlmProviderStatus[]>("/api/llm/status"),
    refetchInterval: (q) => llmPollMs(q.state.data),
  });
}

/** How many papers a research picks, reads in full text (where free) and prepares for chat. */
export type PaperCount = 5 | 10 | 15 | 20;

export function useStartResearch() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ topic, papers }: { topic: string; papers: PaperCount }) =>
      post<JobInfo>("/api/research", { topic, papers }),
    onSuccess: (job) => {
      client.setQueryData(["job", job.id], job);
      client.invalidateQueries({ queryKey: keys.jobs });
    },
  });
}

export function useRetryJob() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (id: number) => post<JobInfo>(`/api/jobs/${id}/retry`),
    onSuccess: (job) => {
      client.setQueryData(["job", job.id], job);
      client.invalidateQueries({ queryKey: keys.jobs });
      if (job.kind === "upload") client.invalidateQueries({ queryKey: ["uploads"] });
    },
  });
}

export const fetchTopic = (id: number) => api<ResearchReport>(`/api/topics/${id}`);

export function useTopic(id: number) {
  return useQuery({ queryKey: keys.topic(id), queryFn: () => fetchTopic(id), enabled: Number.isFinite(id) });
}

/** Which of the topic's papers cite each other (the paper map). One OpenAlex request on the server, cached there
 *  for a week, so it is kept here for an hour too. */
export function useCitations(topicId: number) {
  return useQuery({ queryKey: ["citations", topicId], queryFn: () => api<CitationLinks>(`/api/topics/${topicId}/citations`),
                    staleTime: 3_600_000 });
}

/** Start an analysis (claims, quality, connections, gaps) of a topic as a background job. */
export function useAnalyze(topicId: number) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (refresh: boolean) => post<JobInfo>(`/api/topics/${topicId}/analyze`, { refresh }),
    onSuccess: () => client.invalidateQueries({ queryKey: keys.jobs }),
  });
}

/** Ask for research ideas (new studies + how-to guides) for an analysed topic, as a background job. */
export function useSuggestIdeas(topicId: number) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (refresh: boolean) => post<JobInfo>(`/api/topics/${topicId}/ideas`, { refresh }),
    onSuccess: () => client.invalidateQueries({ queryKey: keys.jobs }),
  });
}

/** Load a topic while the mouse is still on its link: the click then opens it instantly. */
export function usePrefetchTopic() {
  const client = useQueryClient();
  return (id: number) =>
    client.prefetchQuery({ queryKey: keys.topic(id), queryFn: () => fetchTopic(id), staleTime: 60_000 });
}

/** Logged in: nothing from a previous user may remain in the cache. */
function loggedIn(client: QueryClient, user: UserInfo) {
  client.clear();
  client.setQueryData(keys.me, user);
}

/** The password step: the user (logged in), or a CodeChallenge when the server emails a code first. */
export function useLogin() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: { email: string; password: string }) => post<UserInfo | CodeChallenge>("/api/auth/login", body),
    onSuccess: (result) => { if (!isChallenge(result)) loggedIn(client, result); },
  });
}

export function useRegister() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: { email: string; password: string; display_name?: string }) =>
      post<UserInfo | CodeChallenge>("/api/auth/register", body),
    onSuccess: (result) => { if (!isChallenge(result)) loggedIn(client, result); },
  });
}

/** The emailed code -> the session (a login), or the new account + its session (a sign-up). */
export function useVerifyCode() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: { challenge: string; code: string }) => post<UserInfo>("/api/auth/verify", body),
    onSuccess: (user) => loggedIn(client, user),
  });
}

export function useResendCode() {
  return useMutation({
    mutationFn: (challenge: string) => post<CodeChallenge>("/api/auth/resend", { challenge }),
  });
}

/** "Forgot password?": always the same answer, whether or not the address has an account. */
export function useForgotPassword() {
  return useMutation({ mutationFn: (email: string) => post<Notice>("/api/auth/password/forgot", { email }) });
}

export function useResetPassword() {
  return useMutation({
    mutationFn: (body: { token: string; password: string }) => post<Notice>("/api/auth/password/reset", body),
  });
}

/** What the login page may offer: the Google button (only when the server has Google set up), and sign-up. */
export function useAuthProviders() {
  return useQuery({
    queryKey: ["auth-providers"],
    queryFn: () => api<AuthProviders>("/api/auth/providers"),
    staleTime: Infinity,
  });
}

export function useLogout() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: () => post<void>("/api/auth/logout"),
    onSettled: () => { client.clear(); forgetOpenTopics(); },
  });
}

// ---------- questions, chats, search (step 7.6) ----------

export function useReadiness(topicId: number) {
  return useQuery({ queryKey: ["readiness", topicId], queryFn: () => api<Readiness>(`/api/topics/${topicId}/readiness`) });
}

export function usePrepare(topicId: number) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: () => post<JobInfo>(`/api/topics/${topicId}/prepare`),
    onSuccess: () => client.invalidateQueries({ queryKey: keys.jobs }),
  });
}

export function useChats(topicId?: number) {
  return useQuery({
    queryKey: ["chats", topicId ?? "all"],
    queryFn: () => api<ChatInfo[]>(topicId ? `/api/chats?topic_id=${topicId}` : "/api/chats"),
  });
}

export function useChat(chatId: number | null) {
  return useQuery({
    queryKey: ["chat", chatId],
    queryFn: () => api<ChatInfo>(`/api/chats/${chatId}`),
    enabled: chatId !== null && Number.isFinite(chatId),
  });
}

/** Short: 1-6 sentences from 8 passages. Detailed: 4-10 sentences from 15, ordered like a short review.
 *  Agent: the research agent decides its own searches and section reads until code's checks pass. */
export type AnswerDetail = "short" | "detailed" | "agent";

export type AskInput = { question: string; chat_id?: number | null; detail?: AnswerDetail;
                         onEvent?: (event: StreamEvent) => void; signal?: AbortSignal };

export function useAsk(topicId: number) {
  const client = useQueryClient();
  return useMutation({
    // streamed: onEvent hears each event as it arrives (stage, agent, text, sentence, reset); resolves with
    // `done`. `signal` aborts it: the request closes, and the server stops answering.
    mutationFn: ({ onEvent, signal, ...body }: AskInput) =>
      postStream<AskResult>(`/api/topics/${topicId}/ask/stream`, body, onEvent, signal),
    onSuccess: (result) => {
      // append to the cached chat at once (no refetch needed), then refresh the lists
      client.setQueryData<ChatInfo>(["chat", result.chat_id], (old) =>
        old ? { ...old, messages: [...(old.messages ?? []), result.question, result.answer] } : old);
      client.invalidateQueries({ queryKey: ["chat", result.chat_id] });
      client.invalidateQueries({ queryKey: ["chats"] });
      client.invalidateQueries({ queryKey: ["usage"] });
    },
  });
}

export function useDeleteChat() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (chatId: number) => api<void>(`/api/chats/${chatId}`, { method: "DELETE" }),
    onSuccess: () => client.invalidateQueries({ queryKey: ["chats"] }),
  });
}

export function useSearch(query: string) {
  return useQuery({
    queryKey: ["search", query],
    queryFn: () => api<SearchHit[]>(`/api/search?q=${encodeURIComponent(query)}`),
    enabled: query.trim().length >= 2,
    staleTime: 5 * 60_000,
  });
}

/** What happened inside a job (LLM use per step + traced prompts). Loaded only when `enabled` (panel open);
 *  refreshed every few seconds while the job still runs. */
export function useJobDetails(id: number, enabled: boolean, running: boolean) {
  return useQuery({
    queryKey: ["job", id, "details"],
    queryFn: () => api<JobDetails>(`/api/jobs/${id}/details`),
    enabled,
    refetchInterval: running ? 4000 : false,
  });
}

/** Where a job spent its time. Saved when the job ENDS, so it is only asked for once the job is done or failed
 *  (and never changes after that). */
export function useJobTimeline(id: number, enabled: boolean) {
  return useQuery({
    queryKey: ["job", id, "timeline"],
    queryFn: () => api<JobTimeline>(`/api/jobs/${id}/timeline`),
    enabled,
    staleTime: Infinity,
  });
}

// ---------- your own PDFs (uploads) ----------

/** A topic's uploaded PDFs. With `follow` (ONE caller per page: the topic page), the PDFs still being read are
 *  followed LIVE over ONE stream for the whole topic, /api/topics/{id}/uploads/events, never one per file (a
 *  browser allows only ~6 connections per server). Each pushed job goes into the job list (the rows' current
 *  step, the sidebar) and the row's status; a finished one reloads the list. The stream opens only while a PDF
 *  is being read and is closed when the server says `idle`; whenever it is not connected the list is asked
 *  every 2 s instead (the pattern of useJob). */
export function useUploads(topicId: number, { follow = false }: { follow?: boolean } = {}) {
  const client = useQueryClient();
  const enabled = Number.isFinite(topicId);
  const [streaming, setStreaming] = useState(false);
  const query = useQuery({
    queryKey: ["uploads", topicId],
    queryFn: () => api<UploadInfo[]>(`/api/topics/${topicId}/uploads`),
    enabled,
    refetchInterval: (q) => (follow && !streaming && q.state.data?.some(isActive) ? 2000 : false),
  });
  const live = follow && !!query.data?.some(isActive);
  useEffect(() => {
    if (!enabled || !live || typeof EventSource === "undefined") return;
    const source = new EventSource(`/api/topics/${topicId}/uploads/events`);
    let open = false;
    const connected = (now: boolean) => {
      if (now === open) return;
      open = now;
      uploadStreams += now ? 1 : -1;
      setStreaming(now);
    };
    const reload = () => client.invalidateQueries({ queryKey: ["uploads", topicId] });
    source.onopen = () => connected(true);
    source.onerror = () => connected(false);              // reconnecting or gave up: poll until it is back
    source.addEventListener("job", (event) => {
      const job = JSON.parse((event as MessageEvent).data) as JobInfo;
      client.setQueryData<JobInfo[]>(keys.jobs, (list) => withJob(list, job));
      client.setQueryData(["job", job.id], job);
      if (isActive(job)) {                                  // queued -> running: the row says so at once
        client.setQueryData<UploadInfo[]>(["uploads", topicId], (rows) =>
          rows?.map((u) => (u.job_id === job.id ? { ...u, status: job.status as "queued" | "running" } : u)));
      } else {
        void reload();                                      // read (or failed): the row needs its paper / error
      }
    });
    source.addEventListener("idle", () => {                 // nothing left to read: no reconnecting
      source.close();
      connected(false);
      void reload();
    });
    return () => { source.close(); connected(false); };
  }, [topicId, enabled, live, client]);
  return query;
}

/** Send ONE PDF: the request body IS the file (not a form), the server stops reading past its size limit. */
export function useUploadPdf(topicId: number) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (file: File) =>
      api<JobInfo>(`/api/topics/${topicId}/uploads?filename=${encodeURIComponent(file.name)}`,
                   { method: "POST", body: file, headers: { "content-type": "application/pdf" } }),
    onSuccess: (job) => {
      client.setQueryData(["job", job.id], job);
      client.invalidateQueries({ queryKey: ["uploads", topicId] });
      client.invalidateQueries({ queryKey: keys.jobs });
    },
  });
}

export function useRemoveUpload(topicId: number) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (documentId: number) => api<void>(`/api/topics/${topicId}/uploads/${documentId}`, { method: "DELETE" }),
    onSuccess: () => {
      client.invalidateQueries({ queryKey: ["uploads", topicId] });
      client.invalidateQueries({ queryKey: ["readiness", topicId] });
    },
  });
}

// ---------- drafts (the Write tab) ----------

const draftBusy = (d: DraftInfo) => isBusy(d.status);

/** A topic's drafts, newest first. */
export function useDrafts(topicId: number) {
  return useQuery({
    queryKey: ["drafts", topicId],
    queryFn: () => api<DraftSummary[]>(`/api/topics/${topicId}/drafts`),
    enabled: Number.isFinite(topicId),
  });
}

/** One draft. While its job works, the Write tab follows the job (useJob) and refetches this when the job ends;
 *  the slow poll here is only a safety net (a job that finished just before the draft's status was saved). */
export function useDraft(id: number | null) {
  return useQuery({
    queryKey: ["draft", id],
    queryFn: () => api<DraftInfo>(`/api/drafts/${id}`),
    enabled: id !== null && Number.isFinite(id),
    refetchInterval: (q) => (q.state.data && draftBusy(q.state.data) ? 5000 : false),
  });
}

/** After any draft request: put the new state in the cache, refresh the list, and the job list if a job started. */
function useDraftUpdate() {
  const client = useQueryClient();
  return (draft: DraftInfo) => {
    client.setQueryData(["draft", draft.id], draft);
    client.invalidateQueries({ queryKey: ["drafts", draft.topic_id] });
    if (draftBusy(draft)) {
      client.invalidateQueries({ queryKey: keys.jobs });
      client.invalidateQueries({ queryKey: ["usage"] });
    }
  };
}

export function useCreateDraft(topicId: number) {
  const onSuccess = useDraftUpdate();
  return useMutation({
    mutationFn: (brief: DraftBrief) => post<DraftInfo>(`/api/topics/${topicId}/drafts`, brief),
    onSuccess,
  });
}

export function useSaveOutline(id: number) {
  const onSuccess = useDraftUpdate();
  return useMutation({
    mutationFn: (outline: DraftOutline) =>
      api<DraftInfo>(`/api/drafts/${id}/outline`, { method: "PUT", body: JSON.stringify(outline) }),
    onSuccess,
  });
}

export function useWriteDraft(id: number) {
  const onSuccess = useDraftUpdate();
  return useMutation({ mutationFn: () => post<DraftInfo>(`/api/drafts/${id}/write`), onSuccess });
}

export function useRebuildOutline(id: number) {
  const onSuccess = useDraftUpdate();
  return useMutation({ mutationFn: () => post<DraftInfo>(`/api/drafts/${id}/outline`), onSuccess });
}

/** Rewrite ONE section of a done draft (Expand, Simplify, …): 202 with the draft now "revising" and its job_id;
 *  409 unless done, 404 for an unknown section, 429 budget. */
export function useReviseSection(id: number) {
  const onSuccess = useDraftUpdate();
  return useMutation({
    mutationFn: ({ key, body }: { key: string; body: ReviseRequest }) =>
      post<DraftInfo>(`/api/drafts/${id}/sections/${encodeURIComponent(key)}/revise`, body),
    onSuccess,
  });
}

export function useDeleteDraft(topicId: number) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (id: number) => api<void>(`/api/drafts/${id}`, { method: "DELETE" }),
    onSuccess: (_, id) => {
      client.removeQueries({ queryKey: ["draft", id] });
      client.invalidateQueries({ queryKey: ["drafts", topicId] });
    },
  });
}

// ---------- connected apps (3 Dec 2026): MCP clients that logged in through OAuth ----------

export function useConnectedApps() {
  return useQuery({ queryKey: ["connected-apps"], queryFn: () => api<ConnectedApp[]>("/api/connected-apps") });
}

/** Disconnect an app: every token it holds stops at once (its next call gets 401). */
export function useDisconnectApp() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (clientId: string) => api<void>(`/api/connected-apps/${encodeURIComponent(clientId)}`, { method: "DELETE" }),
    onSettled: () => client.invalidateQueries({ queryKey: ["connected-apps"] }),
  });
}

// ---------- the admin panel (/admin): separate admin accounts, their own cookie (sent only to /api/admin) ----------
// Every key starts with "admin": the panel's layout sends the admin back to /admin/login when any of them gets a 401
// (the session ended: 60 minutes unused, or 12 hours after the login), and logging out forgets them all.

/** Which jobs the admin's job list shows. */
export type AdminJobFilter = "all" | "failed" | "running" | "queued" | "done";

export function useAdminMe() {
  return useQuery({ queryKey: ["admin", "me"], queryFn: () => api<AdminMe>("/api/admin/auth/me"), retry: false,
                    refetchInterval: 5 * 60_000 });
}

export function useAdminLogin() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: { email: string; password: string }) => post<AdminMe>("/api/admin/auth/login", body),
    onSuccess: (me) => client.setQueryData(["admin", "me"], me),
  });
}

export function useAdminLogout() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: () => post<void>("/api/admin/auth/logout"),
    onSettled: () => client.removeQueries({ queryKey: ["admin"] }),
  });
}

/** Providers, budgets and today's spend: every 30 s while the page is open (Redis + one day of llm_calls). */
export function useAdminOverview() {
  return useQuery({ queryKey: ["admin", "overview"], queryFn: () => api<AdminOverview>("/api/admin/overview"),
                    refetchInterval: 30_000 });
}

/** Calls, tokens and dollars per UTC day and provider (the dashboard's chart). */
export function useAdminUsage(days: number) {
  return useQuery({ queryKey: ["admin", "usage", days],
                    queryFn: () => api<DayUsage[]>(`/api/admin/usage?days=${days}`),
                    placeholderData: (previous) => previous });
}

/** Spend per purpose and provider over the last `days` UTC days (1 = today). */
export function useAdminSpend(days: number) {
  return useQuery({ queryKey: ["admin", "spend", days],
                    queryFn: () => api<PurposeSpend[]>(`/api/admin/spend?days=${days}`),
                    placeholderData: (previous) => previous });
}

/** What one action (a research run, an Ask question, ...) typically costs in tokens over the last `days` days. */
export function useAdminCosts(days: number) {
  return useQuery({ queryKey: ["admin", "costs", days],
                    queryFn: () => api<ActionCosts>(`/api/admin/costs?days=${days}`),
                    placeholderData: (previous) => previous, staleTime: 60_000 });
}

export function useAdminUsers() {
  return useQuery({ queryKey: ["admin", "users"], queryFn: () => api<AdminUser[]>("/api/admin/users") });
}

export function useAdminUser(id: number) {
  return useQuery({ queryKey: ["admin", "user", id], queryFn: () => api<AdminUserDetail>(`/api/admin/users/${id}`),
                    enabled: Number.isFinite(id) });
}

/** Lock (false) or unlock (true) an account. Then everything about users and the log is read again. */
export function useSetUserActive() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ id, active }: { id: number; active: boolean }) =>
      api<AdminUser>(`/api/admin/users/${id}`, { method: "PATCH", body: JSON.stringify({ is_active: active }) }),
    onSettled: () => client.invalidateQueries({ queryKey: ["admin"] }),
  });
}

/** Sign a user out of every browser (their MCP apps keep working). */
export function useEndUserSessions() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (id: number) => post<void>(`/api/admin/users/${id}/logout`),
    onSettled: () => client.invalidateQueries({ queryKey: ["admin", "actions"] }),
  });
}

/** Disconnect one of a user's MCP apps: every token it holds stops at once. */
export function useAdminDisconnectApp() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ userId, clientId }: { userId: number; clientId: string }) =>
      api<void>(`/api/admin/users/${userId}/apps/${encodeURIComponent(clientId)}`, { method: "DELETE" }),
    onSettled: (_data, _error, { userId }) => {
      client.invalidateQueries({ queryKey: ["admin", "user", userId] });
      client.invalidateQueries({ queryKey: ["admin", "actions"] });
    },
  });
}

export function useAdminJobs(filter: AdminJobFilter, userId: number | null = null) {
  const params = new URLSearchParams({ limit: "100" });
  if (filter !== "all") params.set("status", filter);
  if (userId !== null) params.set("user_id", String(userId));
  return useQuery({ queryKey: ["admin", "jobs", filter, userId],
                    queryFn: () => api<AdminJob[]>(`/api/admin/jobs?${params}`),
                    refetchInterval: 15_000, placeholderData: (previous) => previous });
}

/** Start a failed job again, as its OWNER (their budget applies). */
export function useAdminRetryJob() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (id: number) => post<AdminJob>(`/api/admin/jobs/${id}/retry`),
    onSettled: () => client.invalidateQueries({ queryKey: ["admin"] }),
  });
}

export function useAdminJobTimeline(id: number, enabled: boolean) {
  return useQuery({
    queryKey: ["admin", "job", id, "timeline"],
    queryFn: () => api<JobTimeline>(`/api/admin/jobs/${id}/timeline`),
    enabled,
    staleTime: Infinity,
  });
}

/** Forget the circuit breaker's block of one provider (null = all). */
export function useAdminUnblock() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (provider: string | null) => post<LlmProviderStatus[]>("/api/admin/llm/unblock", { provider }),
    onSettled: () => {
      client.invalidateQueries({ queryKey: ["admin"] });
      client.invalidateQueries({ queryKey: ["llm-status"] });
    },
  });
}

export function useAdminActions(limit = 100) {
  return useQuery({ queryKey: ["admin", "actions", limit],
                    queryFn: () => api<AdminAction[]>(`/api/admin/actions?limit=${limit}`) });
}
