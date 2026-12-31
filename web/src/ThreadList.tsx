import { useEffect, useState } from "react";
import { api, type ThreadSummary } from "./api";
import { Composer } from "./Composer";

export function ThreadList({ open }: { open: (id: string) => void }) {
  const [threads, setThreads] = useState<ThreadSummary[]>();
  const [error, setError] = useState<string>();

  useEffect(() => {
    api
      .threads()
      .then((r) => setThreads(r.threads))
      .catch((e: Error) => setError(e.message));
  }, []);

  const start = async (text: string) => {
    const thread = await api.start(text);
    open(thread.thread_id);
  };

  return (
    <main className="page">
      <h1>New Brief</h1>
      <p className="hint">
        Describe the trip in your own words: award seats with points, or cash fares; who's going,
        from where to where, by when, cabins, cards and limits. Travel Scout asks about anything
        missing.
      </p>
      <Composer placeholder="Six of us, Nice to LA by July 19..." label="Start" send={start} />
      <h2>Briefs</h2>
      {error && <p className="error">{error}</p>}
      {threads === undefined && !error && <p className="hint">Loading...</p>}
      {threads?.length === 0 && <p className="hint">No Briefs yet.</p>}
      <ul className="threads">
        {threads?.map((t) => (
          <li key={t.thread_id}>
            <button className="thread-link" onClick={() => open(t.thread_id)}>
              <span>{t.title}</span>
              <span className={`status status-${t.status.replace(/ /g, "-")}`}>
                {t.pending_version ? `version ${t.pending_version} to approve` : t.status}
              </span>
            </button>
          </li>
        ))}
      </ul>
    </main>
  );
}
