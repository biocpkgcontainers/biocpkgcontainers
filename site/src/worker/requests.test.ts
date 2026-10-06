import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { aliasFileText } from "../shared/spec";
import type { ComboRequestResponse, ComboResponse } from "../shared/types";
import { decodeContent, gitBlobSha } from "./encoding";
import { CLIENT_IP, COMBOS, FakeAssets, FakeKV, FakeLimiter, MAIN_SHA, OWNER, SITE, TURNSTILE_SECRET } from "./test/fakes";
import { errorOf, expectApiHeaders, postRequest, send, useHarness } from "./test/harness";
import fixtures from "./test/python-format.json";

const h = useHarness();

const DESEQ2 = { name: "DESeq2", deps: true, suggests: false };
const RELEASE = { branch: "release", variant: "bioconductor" } as const;
const DEVEL = { branch: "devel", variant: "bioconductor" } as const;
const ID = "e9378fa271a8061d";
const SPEC_PATH = `specs/${ID}.json`;
const RELEASE_ONLY_TEXT = fixtures.specs.find((f) => f.id === ID)!.text;
const REGISTRY = "ghcr.io/biocpkgcontainers";

function body(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return { packages: [DESEQ2], targets: [RELEASE], alias: null, turnstile: "turnstile-token", ...overrides };
}

function post(payload: unknown, headers: Record<string, string> = {}): Promise<Response> {
  return send(h, postRequest(payload, headers));
}

async function ok(response: Response): Promise<ComboRequestResponse> {
  if (response.status !== 200) {
    throw new Error(`expected 200, got ${response.status}: ${await response.text()}`);
  }
  return (await response.json()) as ComboRequestResponse;
}

function comboRefs(id: string, tags: string[], prefix = "biocpkg-combo-"): string[] {
  return tags.map((tag) => `${REGISTRY}/${prefix}${id}:${tag}`);
}

function puts(path: string) {
  return h.upstream.callsTo("PUT", new RegExp(`/contents/${path.replace(/[.]/g, "\\.")}$`));
}

function dispatches() {
  return h.upstream.callsTo("POST", /\/actions\/workflows\/build\.yml\/dispatches$/);
}

describe("POST /api/requests: transport checks", () => {
  it("allows only POST", async () => {
    const response = await send(h, new Request(`${SITE}/api/requests`));
    expect(response.status).toBe(405);
    expect(response.headers.get("allow")).toBe("POST");
  });

  it.each([
    ["missing", undefined],
    ["foreign", "https://evil.example"],
    ["lookalike", "https://biocpkgcontainers.org.evil.example"],
    ["localhost while disabled", "http://localhost:5173"],
  ])("rejects a %s origin", async (_label, origin) => {
    const request = postRequest(body());
    if (origin === undefined) {
      request.headers.delete("origin");
    } else {
      request.headers.set("origin", origin);
    }
    const response = await send(h, request);
    expect(response.status).toBe(403);
    expect(h.upstream.calls).toEqual([]);
  });

  it("accepts localhost origins only when enabled", async () => {
    h.env.ALLOW_LOCALHOST = "1";
    expect((await post(body(), { origin: "http://localhost:5173" })).status).toBe(200);
    expect((await post(body(), { origin: "http://localhost.evil.example" })).status).toBe(403);
    expect((await post(body(), { origin: "https://localhost:5173" })).status).toBe(403);
  });

  it.each(["text/plain", "application/x-www-form-urlencoded", "multipart/form-data"])(
    "rejects content type %s",
    async (type) => {
      const response = await post(body(), { "content-type": type });
      expect(response.status).toBe(415);
    },
  );

  it("accepts a charset parameter", async () => {
    expect((await post(body(), { "content-type": "application/json; charset=utf-8" })).status).toBe(200);
  });

  it("rejects bodies over 16 KiB by declared length", async () => {
    const response = await post(JSON.stringify(body({ turnstile: "x".repeat(17_000) })));
    expect(response.status).toBe(413);
    expect(h.upstream.calls).toEqual([]);
  });

  it("rejects streamed bodies over 16 KiB", async () => {
    const chunk = new TextEncoder().encode("x".repeat(4096));
    let sent = 0;
    const stream = new ReadableStream<Uint8Array>({
      pull(controller) {
        if (sent++ < 5) {
          controller.enqueue(chunk);
        } else {
          controller.close();
        }
      },
    });
    const request = new Request(`${SITE}/api/requests`, {
      method: "POST",
      headers: { origin: SITE, "content-type": "application/json" },
      body: stream,
      duplex: "half",
    } as RequestInit);
    expect((await send(h, request)).status).toBe(413);
  });

  it("returns 503 when the GitHub App is not configured", async () => {
    h.env.GITHUB_APP_PRIVATE_KEY = undefined;
    const response = await post(body());
    expect(response.status).toBe(503);
    expectApiHeaders(response, "no-store");
    expect(h.upstream.calls).toEqual([]);
  });
});

describe("POST /api/requests: rate limits", () => {
  it("limits by client address and globally", async () => {
    await ok(await post(body()));
    expect((h.env.REQUEST_LIMITER as unknown as FakeLimiter).keys).toEqual([CLIENT_IP]);
    expect((h.env.GLOBAL_LIMITER as unknown as FakeLimiter).keys).toEqual(["global"]);
  });

  it("limits IPv6 clients by their /64 network", async () => {
    await ok(await post(body(), { "cf-connecting-ip": "2001:DB8:0:12:aaaa::1" }));
    await ok(await post(body(), { "cf-connecting-ip": "2001:db8::12:bbbb:0:0:2" }));
    expect((h.env.REQUEST_LIMITER as unknown as FakeLimiter).keys).toEqual(["2001:db8:0:12::/64", "2001:db8:0:12::/64"]);
  });

  it("does not count a client over its own limit against the global limit", async () => {
    (h.env.REQUEST_LIMITER as unknown as FakeLimiter).allow = false;
    expect((await post(body())).status).toBe(429);
    expect((h.env.GLOBAL_LIMITER as unknown as FakeLimiter).keys).toEqual([]);
  });

  it.each(["REQUEST_LIMITER", "GLOBAL_LIMITER"] as const)("returns 429 when %s refuses", async (binding) => {
    (h.env[binding] as unknown as FakeLimiter).allow = false;
    const response = await post("not even json");
    expect(response.status).toBe(429);
    expect(response.headers.get("retry-after")).toBe("60");
    expect(h.upstream.calls).toEqual([]);
  });
});

describe("POST /api/requests: validation", () => {
  const many = (n: number) => Array.from({ length: n }, (_, i) => ({ name: `pkg${i}x`, deps: true, suggests: false }));

  it.each<[string, unknown]>([
    ["invalid JSON", "{"],
    ["a JSON array", "[]"],
    ["a JSON string", '"text"'],
    ["unknown top-level keys", body({ force: true })],
    ["missing packages", { targets: [RELEASE], alias: null, turnstile: "t" }],
    ["empty packages", body({ packages: [] })],
    ["101 packages", body({ packages: many(101) })],
    ["a package that is not an object", body({ packages: ["DESeq2"] })],
    ["unknown package keys", body({ packages: [{ ...DESEQ2, version: "1.0" }] })],
    ["a missing package flag", body({ packages: [{ name: "DESeq2", deps: true }] })],
    ["a non-boolean flag", body({ packages: [{ ...DESEQ2, deps: "yes" }] })],
    ["a name starting with a digit", body({ packages: [{ ...DESEQ2, name: "1abc" }] })],
    ["a one-letter name", body({ packages: [{ ...DESEQ2, name: "a" }] })],
    ["a name with an underscore", body({ packages: [{ ...DESEQ2, name: "a_b" }] })],
    ["a name ending in a dot", body({ packages: [{ ...DESEQ2, name: "abc." }] })],
    ["a 65-character name", body({ packages: [{ ...DESEQ2, name: `a${"b".repeat(64)}` }] })],
    ["duplicate packages", body({ packages: [DESEQ2, { ...DESEQ2, deps: false }] })],
    ["missing targets", { packages: [DESEQ2], alias: null, turnstile: "t" }],
    ["empty targets", body({ targets: [] })],
    ["five targets", body({ targets: [RELEASE, RELEASE, RELEASE, RELEASE, RELEASE] })],
    ["an unknown branch", body({ targets: [{ branch: "stable", variant: "bioconductor" }] })],
    ["an unknown variant", body({ targets: [{ branch: "release", variant: "rocker" }] })],
    ["unknown target keys", body({ targets: [{ ...RELEASE, arch: "arm64" }] })],
    ["a non-string alias", body({ alias: 5 })],
    ["an uppercase alias", body({ alias: "MyCombo" })],
    ["a two-character alias", body({ alias: "ab" })],
    ["a 41-character alias", body({ alias: "a".repeat(41) })],
    ["an alias with a double hyphen", body({ alias: "my--combo" })],
    ["an alias ending in a hyphen", body({ alias: "combo-" })],
    ["a reserved alias", body({ alias: "release" })],
    ["an alias that looks like a combo id", body({ alias: "0123456789abcdef" })],
    ["an alias starting with bioc2u-", body({ alias: "bioc2u-tools" })],
    ["a missing turnstile token", { packages: [DESEQ2], targets: [RELEASE], alias: null }],
    ["an empty turnstile token", body({ turnstile: "" })],
    ["a non-string turnstile token", body({ turnstile: 1 })],
    ["an oversized turnstile token", body({ turnstile: "x".repeat(2049) })],
  ])("rejects %s", async (_label, payload) => {
    const response = await post(payload);
    expect(response.status).toBe(400);
    expectApiHeaders(response, "no-store");
    await errorOf(response);
    expect(h.upstream.calls).toEqual([]);
  });

  it("does not echo invalid input", async () => {
    const hostile = "<img src=x onerror=alert(1)>";
    for (const payload of [
      body({ packages: [{ ...DESEQ2, name: hostile }] }),
      body({ targets: [{ branch: hostile, variant: "bioconductor" }] }),
      body({ alias: hostile }),
      body({ [hostile]: 1 }),
    ]) {
      const { message } = await errorOf(await post(payload));
      expect(message).not.toContain("<img");
    }
  });

  it("names duplicate packages, which passed validation", async () => {
    const { message } = await errorOf(await post(body({ packages: [DESEQ2, DESEQ2] })));
    expect(message).toBe("duplicate packages: DESeq2");
  });

  it("accepts a missing or empty alias as no alias", async () => {
    const { alias: _alias, ...withoutAlias } = body();
    expect((await ok(await post(withoutAlias))).alias).toBeNull();
    expect((await ok(await post(body({ alias: "" })))).alias).toBeNull();
  });
});

describe("POST /api/requests: Turnstile", () => {
  it("sends the secret, token and client address", async () => {
    await ok(await post(body()));
    const [verify] = h.upstream.calls.filter((call) => call.url.hostname === "challenges.cloudflare.com");
    expect(verify?.body).toEqual({ secret: TURNSTILE_SECRET, response: "turnstile-token", remoteip: CLIENT_IP });
  });

  it("returns 403 when the token is rejected", async () => {
    h.upstream.turnstile = { success: false };
    const response = await post(body());
    expect(response.status).toBe(403);
    expect(h.upstream.calls.filter((call) => call.url.hostname !== "challenges.cloudflare.com")).toEqual([]);
  });

  it("returns 403 when the token was issued for another hostname", async () => {
    h.upstream.turnstile = { success: true, hostname: "evil.example" };
    expect((await post(body())).status).toBe(403);
    expect(h.upstream.writes()).toEqual([]);
  });

  it("returns 502 when siteverify fails", async () => {
    h.upstream.intercept((call) =>
      call.url.hostname === "challenges.cloudflare.com" ? new Response("oops", { status: 500 }) : undefined,
    );
    const response = await post(body());
    expect(response.status).toBe(502);
    expect((await errorOf(response)).message).not.toContain("oops");
  });
});

describe("POST /api/requests: package availability", () => {
  it("rejects packages missing from a requested branch", async () => {
    const response = await post(body({ packages: [DESEQ2, { name: "NotAPackage", deps: true, suggests: false }] }));
    expect(response.status).toBe(400);
    expect((await errorOf(response)).message).toBe("not available for release: NotAPackage");
    expect(h.upstream.writes()).toEqual([]);
  });

  it("checks every requested branch", async () => {
    const response = await post(
      body({ packages: [{ name: "ggplot2", deps: true, suggests: false }], targets: [RELEASE, DEVEL] }),
    );
    expect((await errorOf(response)).message).toBe("not available for devel: ggplot2");
  });

  it("rejects bioc2u where the branch has no bioc2u base", async () => {
    const response = await post(body({ targets: [{ branch: "devel", variant: "bioc2u" }] }));
    expect(response.status).toBe(400);
    expect((await errorOf(response)).message).toBe("bioc2u images are not available for devel");
  });

  it("parses each names file once per isolate", async () => {
    await ok(await post(body()));
    await ok(await post(body()));
    const fetched = h.upstream.calls.filter((call) => call.url.pathname.endsWith("/names-release.json"));
    expect(fetched).toHaveLength(1);
  });

  it("accepts names files that are not in code-point order", async () => {
    h.upstream.data.set("names-release.json", {
      schema: 1,
      bioc_version: "3.23",
      bioc2u: true,
      names: ["limma", "DESeq2", "a4", "Biobase"],
    });
    await ok(await post(body()));
  });

  it("checks names against the deployed snapshot while the package index is unavailable", async () => {
    (h.env.ASSETS as unknown as FakeAssets).files.set("/data/names-release.json", {
      schema: 1,
      bioc_version: "3.23",
      bioc2u: true,
      names: ["DESeq2"],
    });
    h.upstream.intercept((call) =>
      call.url.pathname.endsWith("/names-release.json") ? new Response("down", { status: 503 }) : undefined,
    );
    expect((await ok(await post(body()))).created).toBe(true);
    const response = await post(body({ packages: [{ name: "limma", deps: true, suggests: false }] }));
    expect((await errorOf(response)).message).toBe("not available for release: limma");
  });

  it("returns 502 when the package index is unavailable", async () => {
    h.upstream.data.delete("names-release.json");
    h.upstream.intercept((call) =>
      call.url.pathname.endsWith("/names-release.json") ? new Response("down", { status: 503 }) : undefined,
    );
    expect((await post(body())).status).toBe(502);
    expect(h.upstream.writes()).toEqual([]);
  });
});

describe("POST /api/requests: combos", () => {
  it("creates a new combo and dispatches its build", async () => {
    const response = await post(body());
    const result = await ok(response);
    expectApiHeaders(response, "no-store");
    expect(result).toEqual({
      id: ID,
      created: true,
      targets: [RELEASE],
      images: [{ ...RELEASE, refs: comboRefs(ID, ["RELEASE_3_23", "release"]) }],
      status_url: `/c/${ID}`,
      build: {
        dispatched: true,
        run_url: "https://github.com/biocpkgcontainers/biocpkgcontainers/actions/runs/9001",
        reason: "dispatched",
      },
      alias: null,
    });

    const [put] = puts(SPEC_PATH);
    expect(put?.body).toMatchObject({ message: `Add combo ${ID}`, branch: "main" });
    expect(put?.body).not.toHaveProperty("sha");
    expect(decodeContent((put?.body as { content: string }).content)).toBe(RELEASE_ONLY_TEXT);
    expect(h.upstream.file(SPEC_PATH)).toBe(RELEASE_ONLY_TEXT);

    expect(dispatches().map((call) => call.body)).toEqual([
      { ref: "devel", inputs: { scope: "combos", ids: `["${ID}"]`, branches: "release", variants: "bioconductor" } },
    ]);
  });

  it("writes the Python-formatted file for unsorted input", async () => {
    const fixture = fixtures.specs.find((f) => f.targets.length === 3)!;
    const result = await ok(
      await post(body({ packages: fixture.spec.packages, targets: [...fixture.targets].reverse() })),
    );
    expect(result.id).toBe(fixture.id);
    expect(h.upstream.file(`specs/${fixture.id}.json`)).toBe(fixture.text);
    expect(dispatches()[0]?.body).toEqual({
      ref: "devel",
      inputs: { scope: "combos", ids: `["${fixture.id}"]`, branches: "devel,release", variants: "bioc2u,bioconductor" },
    });
    expect(result.images.map((image) => image.refs[0])).toEqual([
      `${REGISTRY}/biocpkg-combo-${fixture.id}:devel`,
      `${REGISTRY}/biocpkg-combo-bioc2u-${fixture.id}:RELEASE_3_23`,
      `${REGISTRY}/biocpkg-combo-${fixture.id}:RELEASE_3_23`,
    ]);
  });

  it("uses down-scoped installation tokens and the documented API headers", async () => {
    await ok(await post(body()));
    const tokenRequests = h.upstream.callsTo("POST", /\/access_tokens$/).map((call) => call.body);
    expect(tokenRequests).toEqual([
      { repositories: [COMBOS], permissions: { contents: "write", pull_requests: "write" } },
      { repositories: ["biocpkgcontainers"], permissions: { actions: "write" } },
    ]);
    for (const call of h.upstream.calls.filter((c) => c.url.hostname === "api.github.com")) {
      expect(call.headers.get("user-agent")).toBe("biocpkgcontainers");
      expect(call.headers.get("accept")).toBe("application/vnd.github+json");
      expect(call.headers.get("x-github-api-version")).toBe("2026-03-10");
    }
  });

  it("reuses installation tokens within an isolate", async () => {
    await ok(await post(body()));
    await ok(await post(body({ targets: [RELEASE, DEVEL] })));
    expect(h.upstream.callsTo("POST", /\/access_tokens$/)).toHaveLength(2);
    expect(h.upstream.callsTo("GET", /\/installation$/)).toHaveLength(2);
  });

  it("adds new targets to an existing combo and builds only those", async () => {
    h.upstream.setFile(SPEC_PATH, RELEASE_ONLY_TEXT);
    const result = await ok(await post(body({ targets: [DEVEL, RELEASE] })));
    expect(result.created).toBe(false);
    expect(result.targets).toEqual([DEVEL, RELEASE]);
    expect(result.build).toMatchObject({ dispatched: true, reason: "dispatched" });

    const [put] = puts(SPEC_PATH);
    expect(put?.body).toMatchObject({
      message: `Update targets of combo ${ID}`,
      sha: await gitBlobSha(RELEASE_ONLY_TEXT),
      branch: "main",
    });
    const written = JSON.parse(h.upstream.file(SPEC_PATH)!) as { targets: unknown };
    expect(written.targets).toEqual([DEVEL, RELEASE]);
    expect(dispatches().map((call) => call.body)).toEqual([
      { ref: "devel", inputs: { scope: "combos", ids: `["${ID}"]`, branches: "devel", variants: "bioconductor" } },
    ]);
  });

  it("writes and dispatches nothing when the combo already has every target", async () => {
    h.upstream.setFile(SPEC_PATH, RELEASE_ONLY_TEXT);
    const result = await ok(await post(body()));
    expect(result).toMatchObject({
      id: ID,
      created: false,
      targets: [RELEASE],
      build: { dispatched: false, run_url: null, reason: "up_to_date" },
    });
    expect(h.upstream.writes()).toEqual([]);
    expect(h.upstream.callsTo("POST", /\/access_tokens$/)).toHaveLength(1);
  });

  it("tolerates a dispatch answered with 204", async () => {
    h.upstream.dispatchStatus = 204;
    expect((await ok(await post(body()))).build).toEqual({ dispatched: true, run_url: null, reason: "dispatched" });
  });

  it("keeps the combo when the dispatch fails", async () => {
    h.upstream.intercept((call) =>
      call.url.pathname.endsWith("/dispatches") ? new Response('{"message":"boom"}', { status: 500 }) : undefined,
    );
    const result = await ok(await post(body()));
    expect(result).toMatchObject({
      created: true,
      build: { dispatched: false, run_url: null, reason: "dispatch_failed" },
    });
    expect(h.upstream.file(SPEC_PATH)).toBe(RELEASE_ONLY_TEXT);
  });

  it("re-reads once when another request created the combo first", async () => {
    let raced = false;
    h.upstream.intercept((call) => {
      if (!raced && call.method === "PUT" && call.url.pathname.endsWith(SPEC_PATH)) {
        raced = true;
        h.upstream.setFile(SPEC_PATH, RELEASE_ONLY_TEXT);
        return new Response('{"message":"sha wasn\'t supplied"}', { status: 422 });
      }
      return undefined;
    });
    const result = await ok(await post(body()));
    expect(result).toMatchObject({ created: false, build: { dispatched: false, reason: "up_to_date" } });
    expect(dispatches()).toEqual([]);
  });

  it("returns 409 when the combo keeps changing underneath", async () => {
    h.upstream.setFile(SPEC_PATH, RELEASE_ONLY_TEXT);
    h.upstream.intercept((call) =>
      call.method === "PUT" ? new Response('{"message":"conflict"}', { status: 409 }) : undefined,
    );
    const response = await post(body({ targets: [DEVEL] }));
    expect(response.status).toBe(409);
    expect(puts(SPEC_PATH)).toHaveLength(2);
    expect(dispatches()).toEqual([]);
  });

  it("refuses to merge into a file holding a different spec", async () => {
    h.upstream.setFile(SPEC_PATH, RELEASE_ONLY_TEXT.replace('"deps": true', '"deps": false'));
    expect((await post(body({ targets: [DEVEL] }))).status).toBe(409);
    expect(h.upstream.writes()).toEqual([]);
  });

  it("does not leak GitHub error bodies", async () => {
    h.upstream.intercept((call) =>
      call.method === "GET" && call.url.pathname.includes("/contents/")
        ? new Response('{"message":"internal secret detail"}', { status: 500 })
        : undefined,
    );
    const response = await post(body());
    expect(response.status).toBe(502);
    expect(JSON.stringify(await response.json())).not.toContain("secret detail");
    expect(console.error).toHaveBeenCalledWith(expect.stringContaining("internal secret detail"));
  });
});

describe("POST /api/requests: daily limit of new combos", () => {
  const KEY = "new-combos:2026-10-06";
  const LIMMA = { name: "limma", deps: true, suggests: false };
  let kv: FakeKV;

  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date"], now: new Date("2026-10-06T23:59:00Z") });
    kv = new FakeKV();
    h.env.STATE = kv as unknown as KVNamespace;
    h.env.DAILY_NEW_COMBOS = "2";
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("counts each new combo under its UTC day for two days", async () => {
    await ok(await post(body()));
    expect(kv.puts).toEqual([{ key: KEY, value: "1", options: { expirationTtl: 172_800 } }]);
    await ok(await post(body({ packages: [LIMMA] })));
    expect(kv.values.get(KEY)).toBe("2");
  });

  it("refuses a new combo once the limit is reached, before writing anything", async () => {
    kv.values.set(KEY, "2");
    const response = await post(body());
    expect(response.status).toBe(429);
    expectApiHeaders(response, "no-store");
    expect(response.headers.get("retry-after")).toBe("60");
    expect(await response.json()).toEqual({
      error: {
        code: "daily_limit",
        message: "the daily limit of new combinations has been reached; try again after 00:00 UTC",
      },
    });
    expect(h.upstream.writes()).toEqual([]);
    expect(kv.puts).toEqual([]);
  });

  it("still accepts requests for combos that exist", async () => {
    kv.values.set(KEY, "2");
    h.upstream.setFile(SPEC_PATH, RELEASE_ONLY_TEXT);
    expect((await ok(await post(body()))).build.reason).toBe("up_to_date");
    expect((await ok(await post(body({ targets: [RELEASE, DEVEL] })))).build.reason).toBe("dispatched");
    expect(kv.gets).toEqual([]);
    expect(kv.puts).toEqual([]);
  });

  it("does not count a combo that another request created first", async () => {
    let raced = false;
    h.upstream.intercept((call) => {
      if (!raced && call.method === "PUT" && call.url.pathname.endsWith(SPEC_PATH)) {
        raced = true;
        h.upstream.setFile(SPEC_PATH, RELEASE_ONLY_TEXT);
        return new Response('{"message":"sha wasn\'t supplied"}', { status: 422 });
      }
      return undefined;
    });
    expect((await ok(await post(body()))).created).toBe(false);
    expect(kv.gets).toEqual([KEY]);
    expect(kv.puts).toEqual([]);
  });

  it("starts a new count every UTC day", async () => {
    kv.values.set(KEY, "2");
    vi.setSystemTime(new Date("2026-10-07T00:00:01Z"));
    await ok(await post(body()));
    expect(kv.puts.map((put) => [put.key, put.value])).toEqual([["new-combos:2026-10-07", "1"]]);
  });

  it.each([
    ["without the KV binding", { STATE: undefined }],
    ["without a valid limit", { DAILY_NEW_COMBOS: "lots" }],
  ])("does not limit new combos %s", async (_label, overrides) => {
    kv.values.set(KEY, "500");
    Object.assign(h.env, overrides);
    expect((await ok(await post(body()))).created).toBe(true);
    expect(kv.gets).toEqual([]);
  });
});

describe("POST /api/requests: aliases", () => {
  const ALIAS = "my-combo";
  const ALIAS_PATH = `aliases/${ALIAS}.json`;
  const PULLS = `https://github.com/${OWNER}/${COMBOS}/pull`;

  it("reports an approved alias and includes its images", async () => {
    h.upstream.setFile(ALIAS_PATH, aliasFileText(ID));
    const result = await ok(await post(body({ alias: ALIAS })));
    expect(result.alias).toEqual({ name: ALIAS, state: "approved", pr_url: null });
    expect(result.images[0]?.refs).toEqual([
      ...comboRefs(ID, ["RELEASE_3_23", "release"]),
      ...comboRefs(ALIAS, ["RELEASE_3_23", "release"]),
    ]);
    expect(h.upstream.callsTo("POST", /\/pulls$/)).toEqual([]);
  });

  it("returns 409 before writing anything when the alias belongs to another combo", async () => {
    h.upstream.setFile(ALIAS_PATH, aliasFileText("434da92b86a4178f"));
    const response = await post(body({ alias: ALIAS }));
    expect(response.status).toBe(409);
    expect((await errorOf(response)).message).toBe(`alias ${ALIAS} is already used by another combo`);
    expect(h.upstream.writes()).toEqual([]);
  });

  function openPull(id: string, head = `alias/${ALIAS}`, repo = `${OWNER}/${COMBOS}`) {
    h.upstream.pulls.push({
      number: 7,
      state: "open",
      title: `Add alias ${ALIAS} for combo ${id}`,
      html_url: `https://github.com/${OWNER}/${COMBOS}/pull/7`,
      head: { ref: head, repo: { full_name: repo } },
      base: { ref: "main" },
    });
  }

  it("returns the open pull request of a pending alias", async () => {
    openPull(ID);
    const result = await ok(await post(body({ alias: ALIAS })));
    expect(result.alias).toEqual({ name: ALIAS, state: "pending", pr_url: `${PULLS}/7` });
    expect(h.upstream.callsTo("POST", /\/git\/refs$/)).toEqual([]);
    expect(h.upstream.callsTo("POST", /\/pulls$/)).toEqual([]);
  });

  it("returns 409 when the alias is pending for another combo", async () => {
    openPull("434da92b86a4178f");
    expect((await post(body({ alias: ALIAS }))).status).toBe(409);
    expect(h.upstream.writes()).toEqual([]);
  });

  it("opens a pull request for a new alias", async () => {
    const result = await ok(await post(body({ alias: ALIAS })));
    expect(result.alias).toEqual({ name: ALIAS, state: "pending", pr_url: `${PULLS}/1` });
    expect(result.images[0]?.refs).toEqual(comboRefs(ID, ["RELEASE_3_23", "release"]));

    expect(h.upstream.callsTo("POST", /\/git\/refs$/).map((call) => call.body)).toEqual([
      { ref: `refs/heads/alias/${ALIAS}`, sha: MAIN_SHA },
    ]);
    const [put] = puts(ALIAS_PATH);
    expect(put?.body).toMatchObject({ message: `Add alias ${ALIAS} for combo ${ID}`, branch: `alias/${ALIAS}` });
    expect(h.upstream.file(ALIAS_PATH, `alias/${ALIAS}`)).toBe(aliasFileText(ID));
    expect(h.upstream.file(ALIAS_PATH)).toBeUndefined();

    const [pull] = h.upstream.callsTo("POST", /\/pulls$/);
    const pr = pull?.body as { title: string; head: string; base: string; body: string };
    expect(pr).toMatchObject({ title: `Add alias ${ALIAS} for combo ${ID}`, head: `alias/${ALIAS}`, base: "main" });
    expect(pr.body).toContain("| DESeq2 | yes | no |");
    expect(pr.body).toContain("- release / bioconductor");
    expect(pr.body).toContain(`\`${REGISTRY}/biocpkg-combo-${ALIAS}:RELEASE_3_23\``);
  });

  it("restarts a branch left over from a closed request", async () => {
    h.upstream.setFile("aliases/stale.json", "{}", `alias/${ALIAS}`);
    const result = await ok(await post(body({ alias: ALIAS })));
    expect(result.alias?.state).toBe("pending");
    expect(h.upstream.callsTo("PATCH", /\/git\/refs\/heads\/alias\/my-combo$/).map((call) => call.body)).toEqual([
      { sha: MAIN_SHA, force: true },
    ]);
    expect(h.upstream.file("aliases/stale.json", `alias/${ALIAS}`)).toBeUndefined();
  });

  const OTHER = "434da92b86a4178f";

  /** Runs `change` once, just before the request opens its pull request. */
  function beforePull(change: () => void) {
    let done = false;
    h.upstream.intercept((call) => {
      if (!done && call.method === "POST" && call.url.pathname.endsWith("/pulls")) {
        done = true;
        change();
      }
      return undefined;
    });
  }

  it("keeps the alias file on the branch pointing to the combo its pull request names", async () => {
    beforePull(() => h.upstream.setFile(ALIAS_PATH, aliasFileText(OTHER), `alias/${ALIAS}`));
    const result = await ok(await post(body({ alias: ALIAS })));
    expect(result.alias).toEqual({ name: ALIAS, state: "pending", pr_url: `${PULLS}/1` });
    expect(h.upstream.pulls.map((pull) => pull.title)).toEqual([`Add alias ${ALIAS} for combo ${ID}`]);
    expect(h.upstream.file(ALIAS_PATH, `alias/${ALIAS}`)).toBe(aliasFileText(ID));
  });

  it("returns 409 when a concurrent request opened the pull request for another combo", async () => {
    beforePull(() => {
      h.upstream.setFile(ALIAS_PATH, aliasFileText(ID), `alias/${ALIAS}`);
      openPull(OTHER);
    });
    const response = await post(body({ alias: ALIAS }));
    expect(response.status).toBe(409);
    expect((await errorOf(response)).message).toBe(`alias ${ALIAS} is already requested for another combo`);
    expect(h.upstream.pulls.map((pull) => pull.title)).toEqual([`Add alias ${ALIAS} for combo ${OTHER}`]);
    expect(h.upstream.file(ALIAS_PATH, `alias/${ALIAS}`)).toBe(aliasFileText(OTHER));
  });

  it("shows the new combo, its build and its alias request on the status page at once", async () => {
    const other = fixtures.specs.find((f) => f.id === "434da92b86a4178f")!;
    h.upstream.setFile(`specs/${other.id}.json`, other.text);
    expect((await send(h, new Request(`${SITE}/api/combos/${other.id}`))).status).toBe(200);
    expect((await send(h, new Request(`${SITE}/api/combos/${ID}`))).status).toBe(404);

    await ok(await post(body({ alias: ALIAS })));
    h.upstream.runs.push({
      id: 9001,
      status: "queued",
      conclusion: null,
      html_url: `https://github.com/${OWNER}/biocpkgcontainers/actions/runs/9001`,
      created_at: "2026-10-06T10:00:00Z",
      display_title: `build combos ["${ID}"]`,
    });

    const status = await send(h, new Request(`${SITE}/api/combos/${ID}`));
    expect(status.status).toBe(200);
    const combo = (await status.json()) as ComboResponse;
    expect(combo.pending_aliases).toEqual([{ name: ALIAS, pr_url: `${PULLS}/1` }]);
    expect(combo.runs.map((run) => run.id)).toEqual([9001]);
  });

  it("ignores pull requests from forks with a matching branch name", async () => {
    openPull("434da92b86a4178f", `alias/${ALIAS}`, "someone/combos");
    const result = await ok(await post(body({ alias: ALIAS })));
    expect(result.alias?.pr_url).toBe(`https://github.com/${OWNER}/${COMBOS}/pull/2`);
  });
});
