// The chat API (src/travel_scout/chat_api.py). Every call that changes a
// thread answers with the whole thread.
import { accessToken, signIn } from "./auth";
import { config } from "./config";

export type Ask = { field: string; about: string; vague_words: string };
export type CardRow = { label: string; value: string };
export type StretchQuestion = {
  number: number;
  cabin: string;
  points_per_seat: number;
  limit_points: number;
  limit_stretch: number;
  flight: string;
  asked_at: string;
  answer: "yes" | "no" | null;
  answered_at: string | null;
};
export type Message = {
  kind:
    | "planner"
    | "question"
    | "brief card"
    | "approved"
    | "not approved"
    | "note"
    | "stretch question"
    | "ended"
    | "proposals";
  text: string;
  at: string;
  asks: Ask[];
  card: { version: number; rows: CardRow[] } | null;
  version: number | null;
  reasons: string[];
  stretch: StretchQuestion | null;
};
export type GroupView = { booking_group: string; line: string; details: string[] };
export type Proposal = {
  proposal_id: string;
  flight: string;
  arrives: string | null;
  labels: string[];
  price: string;
  cash_limit_status: string | null;
  groups: GroupView[];
  seats: string[];
  cash_lines: string[];
  booking_links: [string, string][];
  warning: string;
  copy_for_the_group: string;
};
// The same Proposals grouped by the day the award flight leaves, then
// hub city, in the server's order (src/travel_scout/proposal_days.py).
export type Cabin = "economy" | "premium economy" | "business" | "first";
export type Money = { amount: string; currency: string };
export type GroupSeats = {
  booking_group: string;
  cabin: Cabin;
  seats: number;
  points_per_seat: number;
  program: string;
  taxes_per_seat: Money | null;
  was_points_per_seat: number | null;
};
export type LineView = {
  proposal_id: string;
  flight_numbers: string | null;
  departs_at: string | null; // "10:05", local at the hub
  stops: number;
  connections: string[];
  arrives_at: string | null; // local ISO time where the award flight lands
  lands_in: string; // the airport the award flight lands at
  onward: PositioningStep[]; // from there to the Brief's destination
  labels: string[];
  change: string | null; // what the last alert email said: "New", "price dropped", ...
  groups: GroupSeats[];
  timing: "same day" | "night before";
  cards: string[]; // what each Booking Group pays from each card, whole trip
  old_prices: string[]; // e.g. "last seen Dec 26"
};
export type PositioningStep = {
  kind: "flight" | "train" | "stay";
  origin: string;
  destination: string;
  on: string;
  nights: number;
  cost_per_person: Money | null;
  labels: string[]; // e.g. "award", "separate tickets", "estimate"
  arrives_at: string | null;
};
export type HubView = {
  city: string;
  airports: string[];
  home: boolean; // the city the Brief starts from
  from_city: string; // that city, for "From <city>: ..."
  getting_there: PositioningStep[];
  cost_per_person: Money | null;
  best: { cabin: Cabin; points_per_seat: number }[];
  new_lines: number;
  lines: LineView[];
};
export type DayView = { day: string; hubs: HubView[] };
// Fewest points and Least cash, worded by the server the same as the alert
// email (src/travel_scout/picks_view.py).
export type PickView = {
  title: string;
  proposal_id: string;
  day: string;
  hub: string;
  route: string;
  dates: string;
  flight: string;
  price: string;
  notes: string[];
  cards: string[];
};
export type PicksView = { picks: PickView[]; trade: string | null };
// A Cash Brief's Proposals: per departure date, the kept fares per cabin,
// cheapest first (src/travel_scout/cash_proposals.py).
export type CashSegment = {
  airline: string; // IATA code
  flight_number: string;
  origin: string;
  destination: string;
  departs_at: string | null; // local ISO time, e.g. "2027-05-04T09:00:00"
  arrives_at: string | null;
  cabin: string | null; // "economy", "premium_economy", "business" or "first"
};
export type CashProposal = {
  proposal_id: string;
  on: string; // the departure date
  cabin: Cabin; // the cabin searched
  cabin_matches: boolean; // false: Google listed a fare in another cabin
  price: string; // for the whole party
  per_person: string;
  currency: string;
  over_cash_limit: boolean;
  stops: number;
  duration_minutes: number | null;
  departs_at: string | null;
  arrives_at: string | null;
  segments: CashSegment[];
  price_level: "low" | "typical" | "high" | null;
  search_url: string; // the Google Flights search
  seen_at: string;
  lowest_seen: { price: string; currency: string; on: string } | null;
  as_of: string | null; // the day seen, when a newer try of its search failed
};
export type CashDay = {
  day: string;
  cabins: { cabin: Cabin; proposals: CashProposal[] }[]; // first-choice cabin first
};
// Cheapest: cabin is set when the pick isn't in the first-choice cabin.
export type CheapestPick = { proposal_id: string; cabin: string | null };
export type OpenedProposal = {
  proposal: Proposal;
  rechecked: boolean;
  note: string;
  calls_a_day: number;
  calls_used_today: number;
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
  last_build_short: boolean; // the last build couldn't check every price
  proposals: Proposal[];
  days: DayView[];
  picks: PicksView;
  cash_days: CashDay[]; // a Cash Brief's Proposals; empty for an award Brief
  cash_pick: CheapestPick | null;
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
  booked: (id: string) => call<Thread>("POST", `/briefs/${encodeURIComponent(id)}/booked`),
  stop: (id: string) => call<Thread>("POST", `/briefs/${encodeURIComponent(id)}/stop`),
  answerStretch: (id: string, number: number, answer: "yes" | "no") =>
    call<Thread>("POST", `/briefs/${encodeURIComponent(id)}/stretch/${number}`, { answer }),
  // A POST: opening a Proposal may spend a seats.aero call on a recheck.
  openProposal: (id: string, proposalId: string) =>
    call<OpenedProposal>(
      "POST",
      `/briefs/${encodeURIComponent(id)}/proposals/${encodeURIComponent(proposalId)}/open`,
    ),
};
