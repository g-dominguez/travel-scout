// The Proposals tab: the picks (Fewest points and Least cash, with the trade
// between them), a sticky row of day chips (the day the award flight
// leaves Europe), then one row per hub city for that day, in the server's
// order. A hub opens in place to show how to get there from Nice and its
// lines. Opening a line rechecks its seats when the Brief's call budget allows
// (the server decides and says why not).
//
// Deep link: /briefs/{id}?day=YYYY-MM-DD&hub=<city> selects that day and opens
// that hub. The alert email's "+N more" link uses it.
import { useEffect, useState } from "react";
import {
  api,
  type Cabin,
  type DayView,
  type GroupSeats,
  type HubView,
  type LineView,
  type Money,
  type OpenedProposal,
  type PickView,
  type PicksView,
  type PositioningStep,
} from "./api";

const TOP_LINES = 3;

export function Proposals(props: {
  threadId: string;
  days: DayView[];
  picks: PicksView;
  onCallsUsed: (used: number) => void;
}) {
  const { days } = props;
  const [linked] = useState(linkedHub);
  const [day, setDay] = useState(() =>
    days.some((d) => d.day === linked.day) ? linked.day : days[0]?.day,
  );
  const [openHub, setOpenHub] = useState(() => {
    const hubs = days.find((d) => d.day === linked.day)?.hubs ?? [];
    return hubs.find((h) => sameCity(h.city, linked.hub))?.city;
  });

  useEffect(() => {
    // Scroll to the hub the link named, once.
    if (openHub) document.getElementById(hubId(openHub))?.scrollIntoView({ block: "center" });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  if (days.length === 0) {
    return <p className="hint">No Proposals yet. They show here once a search finds seats.</p>;
  }

  const selected = days.find((d) => d.day === day) ?? days[0];
  const choose = (nextDay: string, hub: string | undefined) => {
    setDay(nextDay);
    setOpenHub(hub);
    rememberInLink(nextDay, hub);
  };

  return (
    <section className="proposals" aria-label="Proposals">
      <Picks threadId={props.threadId} picks={props.picks} onCallsUsed={props.onCallsUsed} />
      <div className="day-chips" role="tablist" aria-label="Day the flight leaves Europe">
        {days.map((d) => {
          const lines = d.hubs.reduce((n, h) => n + h.lines.length, 0);
          const fresh = d.hubs.reduce((n, h) => n + h.new_lines, 0);
          const on = d.day === selected.day;
          return (
            <button
              key={d.day}
              role="tab"
              aria-selected={on}
              className={on ? "day-chip selected" : "day-chip"}
              onClick={() => choose(d.day, undefined)}
            >
              <span>{dayLabel(d.day)}</span>
              <span className="small">
                {lines} {lines === 1 ? "option" : "options"}
                {fresh > 0 && <b> · {fresh} new</b>}
              </span>
            </button>
          );
        })}
      </div>
      {selected.hubs.map((h) => (
        <HubRow
          key={`${selected.day}-${h.city}`}
          threadId={props.threadId}
          hub={h}
          expanded={openHub === h.city}
          toggle={() => choose(selected.day, openHub === h.city ? undefined : h.city)}
          onCallsUsed={props.onCallsUsed}
        />
      ))}
    </section>
  );
}

function Picks(props: { threadId: string; picks: PicksView; onCallsUsed: (used: number) => void }) {
  const [first, second] = props.picks.picks;
  if (!first) return null;
  const card = (pick: PickView) => (
    <PickCard key={pick.proposal_id} threadId={props.threadId} pick={pick} onCallsUsed={props.onCallsUsed} />
  );
  return (
    <div className="picks" aria-label="Picks">
      {card(first)}
      {props.picks.trade && <p className="trade">↕ {props.picks.trade}</p>}
      {second && card(second)}
    </div>
  );
}

function PickCard(props: { threadId: string; pick: PickView; onCallsUsed: (used: number) => void }) {
  const p = props.pick;
  return (
    <div className="pick">
      <div className="pick-title">{p.title}</div>
      <div>
        <strong>{p.route}</strong> · {p.dates}
      </div>
      <div className="pick-price">{p.price}</div>
      <div className="hint small">{p.flight}</div>
      {p.notes.length > 0 && (
        <div className="labels pick-notes">
          {p.notes.map((note) => (
            <span key={note} className="label">
              {note}
            </span>
          ))}
        </div>
      )}
      <Cards cards={p.cards} />
      <Opener threadId={props.threadId} proposalId={p.proposal_id} onCallsUsed={props.onCallsUsed} />
    </div>
  );
}

/** What each Booking Group pays from each card, e.g. "Chase 56,300 · Amex 70,375". */
function Cards({ cards }: { cards: string[] }) {
  if (cards.length === 0) return null;
  return (
    <ul className="cards small">
      {cards.map((c) => (
        <li key={c}>{c}</li>
      ))}
    </ul>
  );
}

function HubRow(props: {
  threadId: string;
  hub: HubView;
  expanded: boolean;
  toggle: () => void;
  onCallsUsed: (used: number) => void;
}) {
  const h = props.hub;
  const [all, setAll] = useState(false);
  const shown = all ? h.lines : h.lines.slice(0, TOP_LINES);
  // The cost per person shows here only, not again in "From Nice" below.
  const sub = [
    travelTime(h),
    h.getting_there.length > 0 &&
      (h.cost_per_person ? `${money(h.cost_per_person)}/person` : "cost unknown"),
    `${h.lines.length} ${h.lines.length === 1 ? "option" : "options"}`,
  ].filter(Boolean);
  return (
    <div id={hubId(h.city)} className={props.expanded ? "hub expanded" : "hub"}>
      <button className="hub-head" aria-expanded={props.expanded} onClick={props.toggle}>
        <span className="hub-city">
          {h.city}
          {h.new_lines > 0 && <span className="change new">{h.new_lines} new</span>}
        </span>
        <span className="hub-best">
          {h.best.map((b) => (
            <span key={b.cabin}>
              {CABIN_SHORT[b.cabin]} <strong>{points(b.points_per_seat)}</strong>
            </span>
          ))}
        </span>
        <span className="hint small hub-sub">{sub.join(" · ")}</span>
        <span className="hub-caret" aria-hidden>
          {props.expanded ? "▾" : "▸"}
        </span>
      </button>
      {props.expanded && (
        <div className="hub-body">
          {h.getting_there.length > 0 && (
            <p className="hint small getting-there">
              From Nice: {h.getting_there.map(stepText).join(", then ")}
            </p>
          )}
          <ul className="lines">
            {shown.map((line) => (
              <Line
                key={line.proposal_id}
                threadId={props.threadId}
                line={line}
                onCallsUsed={props.onCallsUsed}
              />
            ))}
          </ul>
          {h.lines.length > TOP_LINES && (
            <button className="more" onClick={() => setAll(!all)}>
              {all ? "Show top 3" : `+${h.lines.length - TOP_LINES} more`}
            </button>
          )}
        </div>
      )}
    </div>
  );
}

function Line(props: { threadId: string; line: LineView; onCallsUsed: (used: number) => void }) {
  const l = props.line;
  const mixed = l.groups.length > 1;
  const programs = [...new Set(l.groups.map((g) => g.program))].join(", ");
  return (
    <li className="line">
      <div className="line-top">
        <span className="line-time">{l.departs_at ?? "--:--"}</span>
        <span className="line-flight">
          {l.flight_numbers ?? "Flight"} to <strong>{l.lands_in}</strong> · {stopsText(l)}
        </span>
        <ChangeTag change={l.change} />
      </div>
      <ul className="line-groups">
        {l.groups.map((g) => (
          <li key={g.booking_group}>
            {mixed && <span className="hint">{g.booking_group}: </span>}
            <GroupPrice group={g} />
          </li>
        ))}
      </ul>
      <div className="hint small">
        {[programs, l.arrives_at && `lands ${l.lands_in} ${landing(l.arrives_at)}`, l.timing]
          .filter(Boolean)
          .join(" · ")}
        {[...l.labels, ...l.old_prices].map((label) => (
          <span key={label} className="label">
            {label}
          </span>
        ))}
      </div>
      {l.onward.map((step, i) => (
        <p key={i} className="onward small">
          then {onwardText(step)}
        </p>
      ))}
      <Cards cards={l.cards} />
      <Opener threadId={props.threadId} proposalId={l.proposal_id} onCallsUsed={props.onCallsUsed} />
    </li>
  );
}

/** Open: recheck the Proposal's seats (when the budget allows) and show it. */
function Opener(props: { threadId: string; proposalId: string; onCallsUsed: (used: number) => void }) {
  const [opened, setOpened] = useState<OpenedProposal>();
  const [shown, setShown] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();

  const open = async () => {
    if (opened) {
      // Already rechecked once on this page: show it again without another call.
      setShown(true);
      return;
    }
    setBusy(true);
    setError(undefined);
    try {
      const result = await api.openProposal(props.threadId, props.proposalId);
      setOpened(result);
      setShown(true);
      props.onCallsUsed(result.calls_used_today);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      {!shown && (
        <button className="open" onClick={open} disabled={busy}>
          {busy ? "Rechecking seats..." : "Open"}
        </button>
      )}
      {error && <p className="error">{error}</p>}
      {opened && shown && (
        <>
          <ProposalDetails opened={opened} />
          <button className="close" onClick={() => setShown(false)}>
            Close
          </button>
        </>
      )}
    </>
  );
}

function GroupPrice({ group: g }: { group: GroupSeats }) {
  return (
    <span>
      {g.seats}× {CABIN_SHORT[g.cabin]} <strong>{points(g.points_per_seat)}</strong>
      <span className="hint"> /seat</span>
      {g.was_points_per_seat !== null && (
        <>
          {" "}
          <s className="hint">{points(g.was_points_per_seat)}</s>
        </>
      )}
      {g.taxes_per_seat && <span className="hint"> + {money(g.taxes_per_seat)} taxes</span>}
    </span>
  );
}

const CHANGES: Record<string, [string, string]> = {
  // what the alert email said -> [tag, style]
  New: ["New", "new"],
  "price dropped": ["Dropped", "drop"],
  "back in availability": ["Back", "back"],
  "seats running low": ["Few seats", "low"],
};

function ChangeTag({ change }: { change: string | null }) {
  if (!change) return null;
  const [text, style] = CHANGES[change] ?? [change, "other"];
  return <span className={`change ${style}`}>{text}</span>;
}

function ProposalDetails({ opened }: { opened: OpenedProposal }) {
  const p = opened.proposal;
  const [copied, setCopied] = useState<string>();
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(p.copy_for_the_group);
      setCopied("Copied");
    } catch {
      setCopied("Couldn't copy: select the text above instead");
    }
  };
  return (
    <div className="details">
      <p className={opened.rechecked ? "recheck" : "recheck stale"}>{opened.note}</p>
      <p>{p.price}</p>
      {p.cash_limit_status && <p>Cash Limit: {p.cash_limit_status}</p>}
      <h3>Booking Groups</h3>
      <ul>
        {p.groups.map((g) => (
          <li key={g.booking_group}>
            <strong>{g.booking_group}</strong>: {g.line}
            <ul className="hint">
              {g.details.map((d) => (
                <li key={d}>{d}</li>
              ))}
            </ul>
          </li>
        ))}
      </ul>
      <h3>Seats</h3>
      <ul>
        {p.seats.map((s) => (
          <li key={s}>{s}</li>
        ))}
      </ul>
      <h3>Cash</h3>
      <ul>
        {p.cash_lines.map((line) => (
          <li key={line}>{line}</li>
        ))}
      </ul>
      {p.booking_links.length > 0 && (
        <>
          <h3>Book</h3>
          <ul>
            {p.booking_links.map(([program, link]) => (
              <li key={program}>
                <a href={link} target="_blank" rel="noreferrer noopener">
                  {program}
                </a>
              </li>
            ))}
          </ul>
        </>
      )}
      <p className="warning">{p.warning}</p>
      <h3>Copy for the group</h3>
      <pre className="copy-text">{p.copy_for_the_group}</pre>
      <button className="open" onClick={copy}>
        {copied ?? "Copy"}
      </button>
    </div>
  );
}

// ---------- the deep link ----------

function linkedHub(): { day?: string; hub?: string } {
  const query = new URLSearchParams(window.location.search);
  return { day: query.get("day") ?? undefined, hub: query.get("hub") ?? undefined };
}

/** Keep the link in step with what's open, so a reload shows the same. */
function rememberInLink(day: string, hub: string | undefined) {
  const query = new URLSearchParams(window.location.search);
  query.set("day", day);
  if (hub) query.set("hub", hub);
  else query.delete("hub");
  window.history.replaceState(null, "", `${window.location.pathname}?${query}`);
}

const sameCity = (a: string, b: string | undefined) =>
  b !== undefined && a.toLowerCase() === b.toLowerCase();
const hubId = (city: string) => `hub-${city.toLowerCase().replace(/[^a-z0-9]+/g, "-")}`;

// ---------- formatting ----------

const CABIN_SHORT: Record<Cabin, string> = {
  first: "First",
  business: "Biz",
  "premium economy": "PE",
  economy: "Eco",
};

/** 53,000 -> "53k"; 52,500 -> "52.5k". */
function points(n: number): string {
  const k = n / 1000;
  return `${Number.isInteger(k) ? k : k.toFixed(1)}k`;
}

function money(m: Money): string {
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: m.currency,
    maximumFractionDigits: 0,
  }).format(Number(m.amount));
}

/** "2027-07-17" -> "Sat, Jul 17". */
function dayLabel(day: string): string {
  return new Date(`${day}T00:00:00Z`).toLocaleDateString("en-US", {
    weekday: "short",
    month: "short",
    day: "numeric",
    timeZone: "UTC",
  });
}

/** A local ISO time, read as written: "2027-07-18T15:20:00" -> "Jul 18, 15:20". */
function landing(local: string): string {
  const day = new Date(`${local.slice(0, 10)}T00:00:00Z`).toLocaleDateString("en-US", {
    month: "short",
    day: "numeric",
    timeZone: "UTC",
  });
  return `${day}, ${local.slice(11, 16)}`;
}

function travelTime(h: HubView): string | null {
  const total = h.minutes_from_nice;
  if (total === null) return null;
  if (total === 0) return "In Nice";
  const hours = Math.floor(total / 60);
  const minutes = total % 60;
  const parts = [hours && `${hours}h`, minutes && `${minutes}m`].filter(Boolean);
  return `${parts.join(" ")} from Nice`;
}

function stopsText(l: LineView): string {
  if (l.stops === 0) return "nonstop";
  const via = l.connections.length ? ` via ${l.connections.join(", ")}` : "";
  return `${l.stops} ${l.stops === 1 ? "stop" : "stops"}${via}`;
}

/** E.g. "JFK to LAX flight, Mon, Jul 19 · award · $45/person · lands 21:10". */
function onwardText(s: PositioningStep): string {
  return [
    `${stepText(s)}`,
    ...s.labels,
    s.kind === "stay" ? null : s.cost_per_person ? `${money(s.cost_per_person)}/person` : "price unknown",
    s.arrives_at?.slice(11, 16) && `lands ${s.arrives_at.slice(11, 16)}`,
  ]
    .filter(Boolean)
    .join(" · ");
}

function stepText(s: PositioningStep): string {
  const on = dayLabel(s.on);
  if (s.kind === "stay") {
    return `${s.nights} ${s.nights === 1 ? "night" : "nights"} in ${s.origin} from ${on}`;
  }
  return `${s.kind} ${s.origin} to ${s.destination} on ${on}`;
}
