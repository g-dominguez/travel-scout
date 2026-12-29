// Sign-in through Cognito's managed login with the authorization code grant
// and PKCE. The app client is public (no secret). Tokens stay in
// sessionStorage, so closing the tab signs the Planner out; there's no refresh
// token kept, so after the access token expires (1 hour) the page signs in
// again, usually without a prompt while the login session lasts.
import { config } from "./config";

const TOKEN = "travel-scout.token";
const PENDING = "travel-scout.pending-login";

type Token = { accessToken: string; expiresAt: number };
type Pending = { verifier: string; state: string; returnTo: string };

function randomText(bytes: number): string {
  return base64url(crypto.getRandomValues(new Uint8Array(bytes)));
}

function base64url(data: Uint8Array): string {
  let text = "";
  for (const byte of data) text += String.fromCharCode(byte);
  return btoa(text).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function redirectUri(): string {
  return `${window.location.origin}/`;
}

export function accessToken(): string | undefined {
  const raw = sessionStorage.getItem(TOKEN);
  if (!raw) return undefined;
  const token = JSON.parse(raw) as Token;
  // A minute's margin so a request doesn't leave with a token about to expire.
  return token.expiresAt - 60_000 > Date.now() ? token.accessToken : undefined;
}

export async function signIn(): Promise<never> {
  const { loginDomain, userPoolClientId } = await config();
  const verifier = randomText(48);
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier));
  const pending: Pending = {
    verifier,
    state: randomText(16),
    // The whole link, so a deep link (?day=&hub=, #stretch-N) survives sign-in.
    returnTo: window.location.pathname + window.location.search + window.location.hash,
  };
  sessionStorage.setItem(PENDING, JSON.stringify(pending));
  const query = new URLSearchParams({
    response_type: "code",
    client_id: userPoolClientId,
    redirect_uri: redirectUri(),
    scope: "openid email",
    state: pending.state,
    code_challenge_method: "S256",
    code_challenge: base64url(new Uint8Array(digest)),
  });
  window.location.assign(`${loginDomain}/oauth2/authorize?${query}`);
  return new Promise<never>(() => {});
}

// After the login page sends the Planner back with ?code=...: trade the code
// for tokens. Returns the path to go back to, or undefined if this load isn't
// a login return.
export async function finishSignIn(): Promise<string | undefined> {
  const params = new URLSearchParams(window.location.search);
  const code = params.get("code");
  const raw = sessionStorage.getItem(PENDING);
  if (!code || !raw) return undefined;
  sessionStorage.removeItem(PENDING);
  const pending = JSON.parse(raw) as Pending;
  if (params.get("state") !== pending.state) throw new Error("The sign-in didn't match; try again.");
  const { loginDomain, userPoolClientId } = await config();
  const response = await fetch(`${loginDomain}/oauth2/token`, {
    method: "POST",
    headers: { "content-type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({
      grant_type: "authorization_code",
      client_id: userPoolClientId,
      code,
      redirect_uri: redirectUri(),
      code_verifier: pending.verifier,
    }),
  });
  if (!response.ok) throw new Error("Sign-in failed; try again.");
  const tokens = (await response.json()) as { access_token: string; expires_in: number };
  const token: Token = {
    accessToken: tokens.access_token,
    expiresAt: Date.now() + tokens.expires_in * 1000,
  };
  sessionStorage.setItem(TOKEN, JSON.stringify(token));
  return pending.returnTo || "/";
}

export async function signOut(): Promise<void> {
  sessionStorage.removeItem(TOKEN);
  const { loginDomain, userPoolClientId } = await config();
  const query = new URLSearchParams({ client_id: userPoolClientId, logout_uri: redirectUri() });
  window.location.assign(`${loginDomain}/logout?${query}`);
}
