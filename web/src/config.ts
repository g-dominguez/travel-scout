// Where the API and the login live. The stack writes config.json next to the
// page when it deploys; for local runs, copy config.example.json to
// public/config.json and fill it from the stack's outputs.
export type Config = {
  apiUrl: string;
  loginDomain: string;
  userPoolClientId: string;
};

let loaded: Promise<Config> | undefined;

export function config(): Promise<Config> {
  loaded ??= fetch("/config.json", { cache: "no-store" }).then((r) => {
    if (!r.ok) throw new Error("config.json is missing");
    return r.json() as Promise<Config>;
  });
  return loaded;
}
