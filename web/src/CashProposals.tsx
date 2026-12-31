// The Proposals tab for a Cash Brief: the Cheapest pick, the same sticky row
// of day chips as award Proposals (the departure date), then that day's
// kept fares per cabin, first-choice cabin first, cheapest first, as the
// server sent them (src/travel_scout/cash_proposals.py). Each fare links to
// its Google Flights search; the Scout never books.
//
// Deep link: /briefs/{id}?day=YYYY-MM-DD selects that day.
import { useState } from "react";
import type { CashDay, CashProposal, CheapestPick } from "./api";
import { dayLabel, money, shortDate } from "./format";

export function CashProposals(props: { days: CashDay[]; pick: CheapestPick | null }) {
  const { days } = props;
  const [day, setDay] = useState(() => {
    const linked = new URLSearchParams(window.location.search).get("day");
    return days.some((d) => d.day === linked) ? linked : days[0]?.day;
  });

  if (days.length === 0) {
    return <p className="hint">No Proposals yet. They show here once a search finds fares.</p>;
  }

  const selected = days.find((d) => d.day === day) ?? days[0];
  const choose = (next: string) => {
    setDay(next);
    const query = new URLSearchParams(window.location.search);
    query.set("day", next);
    query.delete("hub");
    window.history.replaceState(null, "", `${window.location.pathname}?${query}`);
  };

  return (
    <section className="proposals" aria-label="Proposals">
      <Cheapest days={days} pick={props.pick} />
      <div className="day-chips" role="tablist" aria-label="Day the flight leaves">
        {days.map((d) => {
          const fares = d.cabins.reduce((n, c) => n + c.proposals.length, 0);
          const on = d.day === selected.day;
          return (
            <button
              key={d.day}
              role="tab"
              aria-selected={on}
              className={on ? "day-chip selected" : "day-chip"}
              onClick={() => choose(d.day)}
            >
              <span>{dayLabel(d.day)}</span>
              <span className="small">
                {fares} {fares === 1 ? "fare" : "fares"}
              </span>
            </button>
          );
        })}
      </div>
      {selected.cabins.map((c) => (
        <section key={c.cabin} className="cash-cabin" aria-label={c.cabin}>
          <h2 className="cash-cabin-head">
            {capitalized(c.cabin)}
            {c.proposals[0] && <span className="hint small"> from {partyPrice(c.proposals[0])}</span>}
          </h2>
          <ul className="lines">
            {c.proposals.map((p) => (
              <Fare key={p.proposal_id} fare={p} />
            ))}
          </ul>
        </section>
      ))}
    </section>
  );
}

function Cheapest(props: { days: CashDay[]; pick: CheapestPick | null }) {
  const pick = props.pick;
  const fare = pick
    ? props.days
        .flatMap((d) => d.cabins.flatMap((c) => c.proposals))
        .find((p) => p.proposal_id === pick.proposal_id)
    : undefined;
  if (!pick || !fare) return null;
  return (
    <div className="picks">
      <section className="pick" aria-label="Cheapest">
        <div className="pick-title">Cheapest</div>
        <div>
          <strong>{route(fare)}</strong> · {dayLabel(fare.on)}
        </div>
        <div className="pick-price">
          {partyPrice(fare)} <span className="hint small">{perPerson(fare)}</span>
        </div>
        <div className="hint small">{[times(fare), stopsText(fare), flights(fare)].join(" · ")}</div>
        <Flags fare={fare} cabin={pick.cabin} />
        <SearchLink fare={fare} />
      </section>
    </div>
  );
}

function Fare({ fare: f }: { fare: CashProposal }) {
  return (
    <li className="line">
      <div className="line-top">
        <span className="line-time">{times(f)}</span>
        <span className="line-flight">
          {flights(f)} · {stopsText(f)}
        </span>
      </div>
      <div className="line-groups">
        <strong>{partyPrice(f)}</strong> <span className="hint">{perPerson(f)}</span>
      </div>
      <Flags fare={f} cabin={f.cabin_matches ? null : flownCabins(f)} />
      <SearchLink fare={f} />
    </li>
  );
}

/** Price level, lowest seen, the Cash Limit, another cabin and "as of". */
function Flags(props: { fare: CashProposal; cabin: string | null }) {
  const f = props.fare;
  const labels = [
    props.cabin && props.cabin,
    f.over_cash_limit && "over Cash Limit",
    f.as_of && `as of ${shortDate(f.as_of)}`,
  ].filter((x): x is string => Boolean(x));
  return (
    <div className="hint small">
      {f.price_level && (
        <span className={`level level-${f.price_level}`}>{LEVELS[f.price_level]}</span>
      )}
      {f.lowest_seen && (
        <span className="lowest-seen">
          {" "}
          lowest seen {money({ amount: f.lowest_seen.price, currency: f.lowest_seen.currency })} on{" "}
          {shortDate(f.lowest_seen.on)}
        </span>
      )}
      {labels.map((label) => (
        <span key={label} className={label === "over Cash Limit" ? "label over" : "label"}>
          {label}
        </span>
      ))}
    </div>
  );
}

function SearchLink({ fare }: { fare: CashProposal }) {
  return (
    <a className="open search-link" href={fare.search_url} target="_blank" rel="noreferrer noopener">
      Search on Google Flights
    </a>
  );
}

// ---------- formatting ----------

const LEVELS = { low: "Low price", typical: "Typical price", high: "High price" };

const capitalized = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);

const partyPrice = (f: CashProposal) => money({ amount: f.price, currency: f.currency });

const perPerson = (f: CashProposal) => `${money({ amount: f.per_person, currency: f.currency })}/person`;

/** "09:00 – 14:00", with "+1" when it lands a day or more later. */
function times(f: CashProposal): string {
  const clock = (t: string | null) => t?.slice(11, 16) || "--:--";
  let text = `${clock(f.departs_at)} – ${clock(f.arrives_at)}`;
  if (f.departs_at && f.arrives_at) {
    const days = Math.round(
      (Date.parse(`${f.arrives_at.slice(0, 10)}T00:00:00Z`) -
        Date.parse(`${f.departs_at.slice(0, 10)}T00:00:00Z`)) /
        86_400_000,
    );
    if (days > 0) text += ` +${days}`;
  }
  return text;
}

/** "ZZ 7, YY 42". */
const flights = (f: CashProposal) =>
  f.segments.map((s) => `${s.airline} ${s.flight_number}`).join(", ") || "Flight";

function stopsText(f: CashProposal): string {
  if (f.stops === 0) return "nonstop";
  const via = f.segments.slice(0, -1).map((s) => s.destination);
  return `${f.stops} ${f.stops === 1 ? "stop" : "stops"}${via.length ? ` via ${via.join(", ")}` : ""}`;
}

function route(f: CashProposal): string {
  const first = f.segments[0];
  const last = f.segments[f.segments.length - 1];
  return first && last ? `${first.origin} to ${last.destination}` : flights(f);
}

/** The cabins Google priced, when not the one searched: "business". */
function flownCabins(f: CashProposal): string {
  const flown = [...new Set(f.segments.map((s) => s.cabin?.replace(/_/g, " ")).filter(Boolean))];
  return flown.join(" + ") || "another cabin";
}
