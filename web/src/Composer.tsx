import { useState } from "react";

// A message box. Sending is disabled while a send is under way, so a double
// tap can't send twice.
export function Composer(props: {
  placeholder: string;
  label: string;
  send: (text: string) => Promise<void>;
}) {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();

  const submit = async () => {
    if (!text.trim() || busy) return;
    setBusy(true);
    setError(undefined);
    try {
      await props.send(text.trim());
      setText("");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <form
      className="composer"
      onSubmit={(e) => {
        e.preventDefault();
        void submit();
      }}
    >
      <textarea
        value={text}
        placeholder={props.placeholder}
        rows={3}
        maxLength={4000}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) void submit();
        }}
      />
      <button type="submit" disabled={busy || !text.trim()}>
        {busy ? "Sending..." : props.label}
      </button>
      {error && <p className="error">{error}</p>}
    </form>
  );
}
