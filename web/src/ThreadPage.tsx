import { useEffect, useState } from "react";
import { api, type Message, type Thread } from "./api";
import { Composer } from "./Composer";

export function ThreadPage({ threadId }: { threadId: string }) {
  const [thread, setThread] = useState<Thread>();
  const [error, setError] = useState<string>();
  const [approving, setApproving] = useState(false);

  useEffect(() => {
    api
      .thread(threadId)
      .then(setThread)
      .catch((e: Error) => setError(e.message));
  }, [threadId]);

  useEffect(() => {
    window.scrollTo(0, document.body.scrollHeight);
  }, [thread?.messages.length]);

  if (error) return <p className="error page">{error}</p>;
  if (!thread) return <p className="hint page">Loading...</p>;

  const approve = async (version: number) => {
    setApproving(true);
    setError(undefined);
    try {
      setThread(await api.approve(threadId, version));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setApproving(false);
    }
  };

  const ended = thread.status === "ended";
  return (
    <main className="page thread">
      <h1>{thread.title}</h1>
      <p className="budget">
        <span className={`status status-${thread.status.replace(/ /g, "-")}`}>
          {ended ? `ended: ${thread.ended_because}` : thread.status}
          {thread.approved_version ? `, version ${thread.approved_version}` : ""}
        </span>{" "}
        Daily call budget share: <strong>{thread.calls_a_day}</strong> calls a day,{" "}
        {thread.calls_used_today} used today.
      </p>
      <ol className="messages">
        {thread.messages.map((m, i) => (
          <MessageView
            key={i}
            message={m}
            canApprove={
              !ended && !approving && m.card !== null && m.card.version === thread.pending_version
            }
            approve={approve}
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
    </main>
  );
}

function MessageView(props: {
  message: Message;
  canApprove: boolean;
  approve: (version: number) => void;
}) {
  const m = props.message;
  const mine = m.kind === "planner";
  return (
    <li className={`message ${mine ? "mine" : "theirs"} kind-${m.kind.replace(/ /g, "-")}`}>
      <p className="text">{m.text}</p>
      {m.reasons.length > 0 && (
        <ul className="reasons">
          {m.reasons.map((r) => (
            <li key={r}>{r}</li>
          ))}
        </ul>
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
