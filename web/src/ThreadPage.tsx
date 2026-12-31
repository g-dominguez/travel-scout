import { useEffect, useState } from "react";
import { api, type Message, type Thread } from "./api";
import { CashProposals } from "./CashProposals";
import { Composer } from "./Composer";
import { Proposals } from "./Proposals";

type Tab = "chat" | "proposals";

// A link that names a day or hub (?day=&hub=, from an alert email) opens the
// Proposals tab; anything else opens the chat.
const firstTab = (): Tab => {
  const query = new URLSearchParams(window.location.search);
  return query.has("day") || query.has("hub") ? "proposals" : "chat";
};

export function ThreadPage({ threadId, back }: { threadId: string; back: () => void }) {
  const [thread, setThread] = useState<Thread>();
  const [tab, setTab] = useState<Tab>(firstTab);
  const [error, setError] = useState<string>();
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api
      .thread(threadId)
      .then(setThread)
      .catch((e: Error) => setError(e.message));
  }, [threadId]);

  useEffect(() => {
    if (tab !== "chat") return;
    // A Stretch question's email links to #stretch-<n>; otherwise show the latest.
    const target = window.location.hash
      ? document.getElementById(window.location.hash.slice(1))
      : null;
    if (target) target.scrollIntoView();
    else window.scrollTo(0, document.body.scrollHeight);
  }, [thread?.messages.length, tab]);

  if (error && !thread) return <p className="error page">{error}</p>;
  if (!thread) return <p className="hint page">Loading...</p>;

  const act = async (action: () => Promise<Thread>) => {
    setBusy(true);
    setError(undefined);
    try {
      setThread(await action());
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  const approve = (version: number) => act(() => api.approve(threadId, version));
  const answer = (number: number, yes: boolean) =>
    act(() => api.answerStretch(threadId, number, yes ? "yes" : "no"));
  const end = (how: "booked" | "stop") => {
    const question =
      how === "booked"
        ? "Mark this Brief as booked? It stops searching for good."
        : "Stop this Brief? It stops searching for good.";
    if (window.confirm(question)) act(() => (how === "booked" ? api.booked(threadId) : api.stop(threadId)));
  };

  const ended = thread.status === "ended";
  const hasBrief = thread.approved_version !== null || thread.pending_version !== null;
  return (
    <main className="page thread">
      <a
        className="back"
        href="/"
        onClick={(e) => {
          e.preventDefault();
          back();
        }}
      >
        ← All Briefs
      </a>
      <h1>{thread.title}</h1>
      <p className="budget">
        <span className={`status status-${thread.status.replace(/ /g, "-")}`}>
          {ended ? `ended: ${thread.ended_because}` : thread.status}
          {thread.approved_version ? `, version ${thread.approved_version}` : ""}
        </span>{" "}
        Daily call budget share: <strong>{thread.calls_a_day}</strong> calls a day,{" "}
        {thread.calls_used_today} used today.
      </p>
      {!ended && hasBrief && (
        <p className="end-buttons">
          <button className="booked" disabled={busy} onClick={() => end("booked")}>
            Booked
          </button>
          <button className="stop" disabled={busy} onClick={() => end("stop")}>
            Stop
          </button>
        </p>
      )}
      {error && <p className="error">{error}</p>}
      <div className="tabs" role="tablist">
        <button role="tab" aria-selected={tab === "chat"} onClick={() => setTab("chat")}>
          Chat
        </button>
        <button role="tab" aria-selected={tab === "proposals"} onClick={() => setTab("proposals")}>
          Proposals <span className="count">{proposalCount(thread)}</span>
        </button>
      </div>
      {tab === "proposals" ? (
        <ProposalsTab
          thread={thread}
          onCallsUsed={(used) => setThread({ ...thread, calls_used_today: used })}
        />
      ) : (
        <>
          <ol className="messages">
            {thread.messages.map((m, i) => (
              <MessageView
                key={i}
                message={m}
                canApprove={
                  !ended && !busy && m.card !== null && m.card.version === thread.pending_version
                }
                canAnswer={!ended && !busy}
                approve={approve}
                answer={answer}
                seeProposals={() => {
                  setTab("proposals");
                  window.scrollTo(0, 0);
                }}
              />
            ))}
          </ol>
          {!ended && (
            <Composer
              placeholder="Answer, or say what to change..."
              label="Send"
              send={async (text) => setThread(await api.say(threadId, text))}
            />
          )}
        </>
      )}
    </main>
  );
}

/** A Cash Brief's fares, or an award Brief's Proposals by day and hub. */
export function ProposalsTab(props: { thread: Thread; onCallsUsed: (used: number) => void }) {
  const t = props.thread;
  if (t.cash_days.length > 0) return <CashProposals days={t.cash_days} pick={t.cash_pick} />;
  return (
    <Proposals
      threadId={t.thread_id}
      days={t.days}
      picks={t.picks}
      lastBuildShort={t.last_build_short}
      onCallsUsed={props.onCallsUsed}
    />
  );
}

const proposalCount = (t: Thread) =>
  t.proposals.length + t.cash_days.reduce((n, d) => n + d.cabins.reduce((m, c) => m + c.proposals.length, 0), 0);

function MessageView(props: {
  message: Message;
  canApprove: boolean;
  canAnswer: boolean;
  approve: (version: number) => void;
  answer: (number: number, yes: boolean) => void;
  seeProposals: () => void;
}) {
  const m = props.message;
  const mine = m.kind === "planner";
  const stretch = m.stretch;
  return (
    <li
      id={stretch ? `stretch-${stretch.number}` : undefined}
      className={`message ${mine ? "mine" : "theirs"} kind-${m.kind.replace(/ /g, "-")}`}
    >
      <p className="text">{m.text}</p>
      {m.reasons.length > 0 && (
        <ul className="reasons">
          {m.reasons.map((r) => (
            <li key={r}>{r}</li>
          ))}
        </ul>
      )}
      {stretch &&
        (stretch.answer ? (
          <p className="hint">Answered: {stretch.answer}</p>
        ) : (
          props.canAnswer && (
            <p className="answer-buttons">
              <button className="approve" onClick={() => props.answer(stretch.number, true)}>
                Yes, up to {stretch.points_per_seat.toLocaleString("en-US")}
              </button>
              <button className="decline" onClick={() => props.answer(stretch.number, false)}>
                No
              </button>
            </p>
          )
        ))}
      {m.kind === "proposals" && (
        <button className="see-proposals" onClick={props.seeProposals}>
          See Proposals
        </button>
      )}
      {m.card && (
        <div className="card">
          <h3>Brief, version {m.card.version}</h3>
          <dl>
            {m.card.rows.map((row) => (
              <div key={row.label} className="row">
                <dt>{row.label}</dt>
                <dd>{row.value}</dd>
              </div>
            ))}
          </dl>
          {props.canApprove && (
            <button className="approve" onClick={() => props.approve(m.card!.version)}>
              Approve version {m.card.version}
            </button>
          )}
        </div>
      )}
    </li>
  );
}
