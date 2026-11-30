// One fetch wrapper for every API call: JSON in, JSON out, and errors as ApiError with the HTTP status,
// the backend's message ("detail") and Retry-After when the backend sends it (429).

import { readSse } from "../lib/sse";
import { STREAM_EVENTS, type StreamEvent } from "./types";

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
    public retryAfter?: number,
  ) {
    super(message);
  }
}

export async function api<T>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await fetch(path, {
    credentials: "same-origin", // the login cookie (httpOnly: JavaScript never sees it)
    ...init,
    headers: { "content-type": "application/json", ...init.headers },
  });
  if (!response.ok) {
    throw new ApiError(response.status, await errorMessage(response),
                       Number(response.headers.get("retry-after")) || undefined);
  }
  if (response.status === 204) return undefined as T;
  const type = response.headers.get("content-type") ?? "";
  return (type.includes("json") ? response.json() : response.text()) as Promise<T>;
}

async function errorMessage(response: Response): Promise<string> {
  try {
    const body = await response.json();
    if (typeof body.detail === "string") return body.detail;
    if (Array.isArray(body.detail) && body.detail[0]?.msg) return body.detail[0].msg; // FastAPI 422
  } catch {
    /* not JSON */
  }
  return response.statusText || `HTTP ${response.status}`;
}

export const post = <T>(path: string, body?: unknown) =>
  api<T>(path, { method: "POST", body: body === undefined ? undefined : JSON.stringify(body) });

/** True for the error a fetch throws when its AbortSignal fired (the user left, or asked something else). */
export const isAbort = (error: unknown): boolean =>
  error instanceof DOMException ? error.name === "AbortError" : (error as { name?: string } | null)?.name === "AbortError";

/** POST, then read the reply as Server-Sent Events: `onEvent` gets each progress event (data parsed from JSON)
 *  as it arrives, and the promise resolves with the `done` event's data. Errors before the stream (404, 409,
 *  429) come as a normal JSON reply; errors during it as an `error` event ({detail, status, retry_after}): both
 *  become ApiError with the backend's status. `signal` stops the request (and with it the server's work). */
export async function postStream<T>(path: string, body: unknown, onEvent: (event: StreamEvent) => void = () => {},
                                    signal?: AbortSignal): Promise<T> {
  const response = await fetch(path, {
    method: "POST",
    credentials: "same-origin",
    headers: { "content-type": "application/json", accept: "text/event-stream" },
    body: JSON.stringify(body),
    signal,
  });
  if (!response.ok) {
    throw new ApiError(response.status, await errorMessage(response),
                       Number(response.headers.get("retry-after")) || undefined);
  }
  let result: { value: T } | null = null;
  let failure: ApiError | null = null;
  await readSse(response, ({ event, data }) => {
    let parsed: unknown;
    try {
      parsed = JSON.parse(data);
    } catch {
      throw new ApiError(502, "the server sent a broken event; please try again");   // readSse cancels the read
    }
    if (event === "done") result = { value: parsed as T };
    else if (event === "error") failure = streamError(parsed);
    else if ((STREAM_EVENTS as readonly string[]).includes(event)) onEvent({ event, data: parsed } as StreamEvent);
    // other events: ignored (a newer server may send more)
  });
  if (failure) throw failure;
  if (!result) throw new ApiError(502, "the connection closed before the answer was finished");
  return (result as { value: T }).value;
}

/** The `error` event's payload as an ApiError: its status (429 = the AI is busy or the budget is used up) or 500. */
export function streamError(payload: unknown): ApiError {
  const p = (payload ?? {}) as { detail?: unknown; status?: unknown; retry_after?: unknown };
  const status = typeof p.status === "number" && p.status >= 400 && p.status < 600 ? p.status : 500;
  const detail = typeof p.detail === "string" && p.detail ? p.detail : "the answer failed";
  return new ApiError(status, detail, typeof p.retry_after === "number" ? p.retry_after : undefined);
}
