import { randomUUID } from "node:crypto";
import open from "open";
import { API_URL, WEB_URL } from "../config.js";
import { saveApiKey } from "../credentials.js";
import { dim, ok, spinner, text } from "../theme.js";

// Same field lib/onboarding-wizard.ts's isWizardCompleteForWeb and
// GET /v1/onboarding/status both read off orgs.onboarding_completed --
// the one real "is this org set up" answer now (see brain.py's own
// docstring on this endpoint). gnt login no longer assumes "key minted"
// means "set up" the way it implicitly used to (that was this command's
// own onboarding proxy, same one lib/onboarding-complete.ts's web-side
// version got retired for) -- it asks the same real question the
// dashboard does instead.
export async function fetchOnboardingCompleted(key: string): Promise<boolean | null> {
  try {
    const res = await fetch(`${API_URL}/v1/onboarding/status`, {
      headers: { Authorization: `Bearer ${key}` },
    });
    if (!res.ok) return null;
    const body = await res.json();
    return typeof body.onboarding_completed === "boolean" ? body.onboarding_completed : null;
  } catch {
    return null;
  }
}

const LOGIN_TIMEOUT_MS = 5 * 60 * 1000;
const POLL_INTERVAL_MS = 2000;

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

const MINT_HINT = "docker compose exec api uv run python scripts/create_cli_key.py";

// Checks the key against the API before saving it, so a typo or a key from
// another stack fails here and not on the first real command. /v1/whoami
// needs an admin key, which is what create_cli_key.py mints.
export async function loginWithKey(key: string): Promise<void> {
  if (!key.startsWith("gnt_live_")) {
    throw new Error(`That doesn't look like a gnt key (they start with gnt_live_). Mint one with: ${MINT_HINT}`);
  }
  let res: Response;
  try {
    res = await fetch(`${API_URL}/v1/whoami`, { headers: { Authorization: `Bearer ${key}` } });
  } catch {
    throw new Error(`Couldn't reach ${API_URL}. Is the stack running? (docker compose up -d)`);
  }
  if (!res.ok) {
    throw new Error(`${API_URL} rejected that key (HTTP ${res.status}). Mint a fresh one with: ${MINT_HINT}`);
  }
  const body = await res.json();
  saveApiKey(key);
  console.log(ok(`Logged in to ${API_URL} as org ${body.org_id}. Credentials saved to ~/.gnt/credentials.json`));
}

export async function login(options: { key?: string } = {}): Promise<void> {
  if (options.key) return loginWithKey(options.key);
  console.log(dim(`Self-hosting with no web app? Run ${MINT_HINT}, then gnt login --key <key>.`));
  const wait = spinner("Waiting for you to sign in…");
  try {
    const loginId = randomUUID();
    const loginUrl = `${WEB_URL}/cli-login?login_id=${loginId}`;
    // Printed so a stuck flow is debuggable, and so an old tab from a
    // previous run is never mistaken for this one — login_id is unique per
    // invocation and a stale tab's key was already consumed (or expired)
    // server-side, so it can't deliver here either way.
    console.log(dim(loginUrl));
    open(loginUrl).catch(() => {
      console.log(text("Couldn't open a browser automatically — open the URL above manually."));
    });

    // Polls a server-side pending-login slot rather than running a local
    // HTTP server for the browser to POST back to -- Chrome's Local
    // Network Access policy now gates any fetch from a public https page
    // to a loopback address behind an explicit permission prompt the user
    // has to grant first, which login.ts's old server-side CORS headers
    // alone can't satisfy (they used to be enough under the older Private
    // Network Access preflight, before Chrome added the permission
    // requirement on top). Polling the real API instead sidesteps browser
    // loopback access entirely — same handshake shape `gh auth login`/
    // `vercel login` use.
    const deadline = Date.now() + LOGIN_TIMEOUT_MS;
    let key: string | undefined;
    let keyId: string | null = null;
    while (Date.now() < deadline) {
      const res = await fetch(`${API_URL}/v1/settings/cli-key/poll?login_id=${loginId}`);
      if (res.status === 200) {
        const body = await res.json();
        key = body.key;
        keyId = typeof body.key_id === "string" ? body.key_id : null;
        break;
      }
      await sleep(POLL_INTERVAL_MS);
    }
    if (!key) throw new Error("Timed out waiting for browser login.");

    saveApiKey(key, keyId);

    // Best-effort -- a network hiccup here must not make an otherwise-
    // successful login look like it failed. onboarding_completed is null
    // (not false) when this can't be determined, so it gets its own
    // branch rather than folding into the "not done yet" message.
    const onboardingCompleted = await fetchOnboardingCompleted(key);
    if (onboardingCompleted === true) {
      wait.stop(
        `${ok("Logged in.")} ${text("✓ set up")} — ${dim(`${WEB_URL}/welcome`)}`,
      );
    } else if (onboardingCompleted === false) {
      // The org exists (the key mint above needs one) but hasn't finished
      // the browser wizard -- same one every website signup goes through
      // (see cli-login-client.tsx's own comment), not something this
      // command tries to walk through itself anymore.
      wait.stop(
        `${ok("Logged in.")} ${text("Setup isn't finished yet")} — finish it at ${dim(`${WEB_URL}/onboarding`)}`,
      );
    } else {
      wait.stop(ok("Logged in. Credentials saved to ~/.gnt/credentials.json"));
    }
  } catch (err) {
    // Every rejection path above (timeout, malformed poll response body)
    // lands here — the spinner must stop before the error reaches
    // index.ts's top-level handler, or it's left mid-line garbling
    // whatever gets printed next.
    wait.stop();
    throw err;
  }
}
