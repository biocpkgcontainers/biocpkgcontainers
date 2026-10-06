import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { base64ToBytes, utf8 } from "./encoding";
import { generateTestKey, INSTALLATION_ID, testEnv, toPem, type TestKey } from "./test/fakes";

type AppModule = typeof import("./app");

let key: TestKey;
let app: AppModule;
let tokenLifetimeMs: number;
let calls: Request[];

function decode(part: string): unknown {
  const base64 = part.replace(/-/g, "+").replace(/_/g, "/");
  return JSON.parse(new TextDecoder().decode(base64ToBytes(base64.padEnd(Math.ceil(base64.length / 4) * 4, "="))));
}

beforeAll(async () => {
  key = await generateTestKey();
}, 60_000);

beforeEach(async () => {
  vi.resetModules();
  app = await import("./app");
  calls = [];
  tokenLifetimeMs = 60 * 60 * 1000;
  vi.spyOn(console, "error").mockImplementation(() => {});
  vi.stubGlobal("fetch", async (input: RequestInfo | URL, init?: RequestInit) => {
    const request = new Request(input as RequestInfo, init);
    calls.push(request);
    if (request.url.endsWith("/installation")) {
      return Response.json({ id: INSTALLATION_ID });
    }
    return Response.json(
      { token: `ghs_${calls.length}`, expires_at: new Date(Date.now() + tokenLifetimeMs).toISOString() },
      { status: 201 },
    );
  });
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("app JWT", () => {
  it("carries the documented claims and verifies with the app key", async () => {
    const now = Date.UTC(2026, 9, 6, 12, 0, 0);
    const token = await app.appJwt(testEnv(key.pkcs1Pem), now);
    const [header, payload, signature] = token.split(".") as [string, string, string];
    expect(decode(header)).toEqual({ alg: "RS256", typ: "JWT" });
    expect(decode(payload)).toEqual({ iat: now / 1000 - 60, exp: now / 1000 + 540, iss: "Iv23testclient" });
    const signatureBytes = base64ToBytes(
      signature.replace(/-/g, "+").replace(/_/g, "/").padEnd(Math.ceil(signature.length / 4) * 4, "="),
    );
    expect(
      await crypto.subtle.verify("RSASSA-PKCS1-v1_5", key.publicKey, signatureBytes, utf8(`${header}.${payload}`)),
    ).toBe(true);
  });

  it("accepts a PKCS#8 key", async () => {
    const token = await app.appJwt(testEnv(toPem("PRIVATE KEY", key.pkcs8)));
    expect(token.split(".")).toHaveLength(3);
  });

  it("is reused for five minutes", async () => {
    const env = testEnv(key.pkcs1Pem);
    const now = Date.now();
    const first = await app.appJwt(env, now);
    expect(await app.appJwt(env, now + 299_000)).toBe(first);
    expect(await app.appJwt(env, now + 301_000)).not.toBe(first);
  });

  it("reports an unusable key as unavailable", async () => {
    const pem = "-----BEGIN RSA PRIVATE KEY-----\nAAAA\n-----END RSA PRIVATE KEY-----";
    const error = await app.appJwt(testEnv(pem)).catch((e: unknown) => e);
    expect(error).toMatchObject({ name: "ApiFailure", status: 503 });
  });
});

describe("installation tokens", () => {
  it("requests a token limited to one repository", async () => {
    const token = await app.installationToken(testEnv(key.pkcs1Pem), "combos", app.COMBOS_PERMISSIONS);
    expect(token).toBe("ghs_2");
    const [lookup, mint] = calls;
    expect(lookup?.url).toBe("https://api.github.com/repos/biocpkgcontainers/combos/installation");
    expect(lookup?.headers.get("authorization")).toMatch(/^Bearer [\w-]+\.[\w-]+\.[\w-]+$/);
    expect(mint?.url).toBe(`https://api.github.com/app/installations/${INSTALLATION_ID}/access_tokens`);
    expect(await mint?.json()).toEqual({
      repositories: ["combos"],
      permissions: { contents: "write", pull_requests: "write" },
    });
  });

  it("caches tokens until five minutes before they expire", async () => {
    const env = testEnv(key.pkcs1Pem);
    await app.installationToken(env, "combos", app.COMBOS_PERMISSIONS);
    await app.installationToken(env, "combos", app.COMBOS_PERMISSIONS);
    expect(calls).toHaveLength(2);

    await app.installationToken(env, "biocpkgcontainers", app.BUILDER_PERMISSIONS);
    expect(calls).toHaveLength(4);
  });

  it("refreshes tokens close to expiry", async () => {
    tokenLifetimeMs = 4 * 60 * 1000;
    const env = testEnv(key.pkcs1Pem);
    await app.installationToken(env, "combos", app.COMBOS_PERMISSIONS);
    await app.installationToken(env, "combos", app.COMBOS_PERMISSIONS);
    expect(calls.filter((call) => call.url.endsWith("/access_tokens"))).toHaveLength(2);
    expect(calls.filter((call) => call.url.endsWith("/installation"))).toHaveLength(1);
  });

  it("reports a missing installation as unavailable", async () => {
    vi.stubGlobal("fetch", async () => Response.json({ message: "Not Found" }, { status: 404 }));
    const error = await app
      .installationToken(testEnv(key.pkcs1Pem), "combos", app.COMBOS_PERMISSIONS)
      .catch((e: unknown) => e);
    expect(error).toMatchObject({ name: "ApiFailure", status: 503 });
  });
});
