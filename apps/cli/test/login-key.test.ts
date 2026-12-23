// gnt login --key: the self-host login path. GNT_CONFIG_DIR is set before
// the dynamic imports so nothing here touches a real ~/.gnt (same ordering
// reason as logout.test.ts).
import { afterEach, beforeEach, expect, mock, test } from "bun:test";
import { existsSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const testConfigDir = mkdtempSync(join(tmpdir(), "gnt-login-key-test-"));
process.env.GNT_CONFIG_DIR = testConfigDir;

const { tryLoadCredentials } = await import("../src/credentials.js");
const { loginWithKey } = await import("../src/commands/login.js");

const credentialsPath = join(testConfigDir, "credentials.json");
const KEY = "gnt_live_test_key";

let originalFetch: typeof fetch;

beforeEach(() => {
  originalFetch = globalThis.fetch;
});

afterEach(() => {
  globalThis.fetch = originalFetch;
  rmSync(credentialsPath, { force: true });
});

test("saves a key the API accepts, after checking it against /v1/whoami", async () => {
  const fetchMock = mock(() =>
    Promise.resolve(new Response(JSON.stringify({ org_id: "local", role: "admin" }), { status: 200 })),
  );
  globalThis.fetch = fetchMock as unknown as typeof fetch;

  await loginWithKey(KEY);

  const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
  expect(url.endsWith("/v1/whoami")).toBe(true);
  expect((init.headers as Record<string, string>).Authorization).toBe(`Bearer ${KEY}`);
  expect(tryLoadCredentials()?.apiKey).toBe(KEY);
});

test("refuses a key the API rejects and saves nothing", async () => {
  globalThis.fetch = mock(() => Promise.resolve(new Response("", { status: 401 }))) as unknown as typeof fetch;

  await expect(loginWithKey(KEY)).rejects.toThrow("rejected that key (HTTP 401)");
  expect(existsSync(credentialsPath)).toBe(false);
});

test("says the stack is unreachable instead of saving an unchecked key", async () => {
  globalThis.fetch = mock(() => Promise.reject(new Error("ECONNREFUSED"))) as unknown as typeof fetch;

  await expect(loginWithKey(KEY)).rejects.toThrow("Is the stack running?");
  expect(existsSync(credentialsPath)).toBe(false);
});

test("rejects something that isn't a gnt key without calling the API", async () => {
  const fetchMock = mock(() => Promise.resolve(new Response("", { status: 200 })));
  globalThis.fetch = fetchMock as unknown as typeof fetch;

  await expect(loginWithKey("sk-ant-not-a-gnt-key")).rejects.toThrow("start with gnt_live_");
  expect(fetchMock).not.toHaveBeenCalled();
});
