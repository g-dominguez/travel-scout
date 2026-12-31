import { useEffect, useState } from "react";
import { finishSignIn, signOut } from "./auth";
import { ThreadList } from "./ThreadList";
import { ThreadPage } from "./ThreadPage";

// Two pages: the list of threads at "/", and one thread at "/briefs/{id}"
// (the link alert emails use).
function threadIdIn(path: string): string | undefined {
  const match = /^\/briefs\/([^/]+)\/?$/.exec(path);
  return match ? decodeURIComponent(match[1]) : undefined;
}

export function App() {
  const [path, setPath] = useState<string | undefined>();
  const [error, setError] = useState<string>();

  useEffect(() => {
    finishSignIn()
      .then((returnTo) => {
        if (returnTo) window.history.replaceState(null, "", returnTo);
        setPath(window.location.pathname);
      })
      .catch((e: Error) => setError(e.message));
    const onPop = () => setPath(window.location.pathname);
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, []);

  const go = (to: string) => {
    window.history.pushState(null, "", to);
    setPath(to);
  };

  const threadId = path === undefined ? undefined : threadIdIn(path);
  return (
    <div className="app">
      <header className="top">
        <a
          href="/"
          onClick={(e) => {
            e.preventDefault();
            go("/");
          }}
        >
          Travel Scout
        </a>
        <button className="link" onClick={() => void signOut()}>
          Sign out
        </button>
      </header>
      {error && <p className="error">{error}</p>}
      {path !== undefined &&
        (threadId ? (
          <ThreadPage key={threadId} threadId={threadId} back={() => go("/")} />
        ) : (
          <ThreadList open={(id) => go(`/briefs/${encodeURIComponent(id)}`)} />
        ))}
    </div>
  );
}
