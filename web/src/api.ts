// The chat API (src/travel_scout/chat_api.py). Every call that changes a
// thread answers with the whole thread.
import { accessToken, signIn } from "./auth";
import { config } from "./config";

export type Ask = { field: string; about: string; vague_words: string };
export type CardRow = { label: string; value: string };
export type Message = {
  kind: "planner" | "question" | "brief card" | "approved" | "not approved" | "note";
  text: string;
  at: string;
  asks: Ask[];
  card: { version: number; rows: CardRow[] } | null;
  version: number | null;
  reasons: string[];
};
export type Thread = {
  thread_id: string;
  title: string;
  status: "drafting" | "waiting for approval" | "running" | "ended";
  messages: Message[];
  approved_version: number | null;
  pending_version: number | null;
  calls_a_day: number;
  calls_used_today: number;
  ended_because: string | null;
};
export type ThreadSummary = Pick<Thread, "thread_id" | "title" | "status" | "pending_version">;

async function call<T>(method: string, path: string, body?: unknown): Promise<T> {
  const token = accessToken();
  if (!token) return signIn();
  const { apiUrl } = await config();
  const response = await fetch(`${apiUrl}${path}`, {
    method,
    headers: { authorization: `Bearer ${token}`, "content-type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (response.status === 401) return signIn();
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.message ?? `Request failed (${response.status})`);
  return data as T;
}

export const api = {
  threads: () => call<{ threads: ThreadSummary[] }>("GET", "/briefs"),
  start: (text: string) => call<Thread>("POST", "/briefs", { text }),
  thread: (id: string) => call<Thread>("GET", `/briefs/${encodeURIComponent(id)}`),
  say: (id: string, text: string) =>
    call<Thread>("POST", `/briefs/${encodeURIComponent(id)}/messages`, { text }),
  approve: (id: string, version: number) =>
    call<Thread>("POST", `/briefs/${encodeURIComponent(id)}/approve`, { version }),
};
