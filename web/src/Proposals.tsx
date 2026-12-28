// The Brief's current Proposals, best first. Opening one rechecks its seats
// when the Brief's call budget allows (the server decides and says why not).
import { useState } from "react";
import { api, type OpenedProposal, type Proposal } from "./api";

export function Proposals(props: {
  threadId: string;
  proposals: Proposal[];
  onCallsUsed: (used: number) => void;
}) {
  if (props.proposals.length === 0) return null;
  return (
    <section className="proposals" aria-label="Proposals">
      <h2>
        Proposals <span className="hint">({props.proposals.length}, best first)</span>
      </h2>
      <ol>
        {props.proposals.map((p) => (
          <ProposalItem
            key={p.proposal_id}
            threadId={props.threadId}
            proposal={p}
            onCallsUsed={props.onCallsUsed}
          />
        ))}
      </ol>
    </section>
  );
}

function ProposalItem(props: {
  threadId: string;
  proposal: Proposal;
  onCallsUsed: (used: number) => void;
}) {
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
      const result = await api.openProposal(props.threadId, props.proposal.proposal_id);
      setOpened(result);
      setShown(true);
      props.onCallsUsed(result.calls_used_today);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const p = opened?.proposal ?? props.proposal;
  return (
    <li className="proposal">
      <p className="flight">{p.flight}</p>
      {p.arrives && <p className="hint">{p.arrives}</p>}
      {p.labels.length > 0 && (
        <p className="labels">
          {p.labels.map((label) => (
            <span key={label} className="label">
              {label}
            </span>
          ))}
        </p>
      )}
      <p className="price">{p.price}</p>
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
    </li>
  );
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
