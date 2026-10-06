import { describe, expect, it } from "vitest";
import type { ConfigResponse } from "../shared/types";
import { FakeAssets, FakeContext, RELEASE_NAMES } from "./test/fakes";
import { errorOf, expectApiHeaders, get, useHarness } from "./test/harness";

const h = useHarness();

const SNAPSHOT = {
  generated: "2026-10-01T03:41:00Z",
  branches: { devel: { bioc_version: "3.24", bioc2u: false }, release: { bioc_version: "3.23", bioc2u: true } },
};

function assets(): FakeAssets {
  return h.env.ASSETS as unknown as FakeAssets;
}

describe("routing", () => {
  it("serves non-API paths from static assets", async () => {
    const response = await get(h, "/request");
    expect(await response.text()).toBe("asset");
  });

  it("returns 404 for unknown API paths", async () => {
    const response = await get(h, "/api/unknown");
    expect(response.status).toBe(404);
    expectApiHeaders(response, "no-store");
    await errorOf(response);
  });
});

describe("GET /api/config", () => {
  it("describes the deployment", async () => {
    const response = await get(h, "/api/config");
    expectApiHeaders(response, "public, max-age=300");
    expect((await response.json()) as ConfigResponse).toEqual({
      requests_enabled: true,
      turnstile_sitekey: "0x4AAAAAAAtest",
      registry: "ghcr.io/biocpkgcontainers",
      images: {
        package: { bioconductor: "biocpkg-{lid}", bioc2u: "biocpkg-bioc2u-{lid}" },
        combo: { bioconductor: "biocpkg-combo-{lid}", bioc2u: "biocpkg-combo-bioc2u-{lid}" },
      },
      limits: { max_selected: 100, max_install: 2500, max_targets: 4 },
      builder_repo: "biocpkgcontainers/biocpkgcontainers",
      combos_repo: "biocpkgcontainers/combos",
    });
  });

  it.each([
    ["the private key", { GITHUB_APP_PRIVATE_KEY: undefined }],
    ["the client id", { GITHUB_APP_CLIENT_ID: "" }],
    ["the Turnstile secret", { TURNSTILE_SECRET: undefined }],
    ["the Turnstile site key", { TURNSTILE_SITEKEY: "" }],
  ])("disables requests without %s", async (_label, overrides) => {
    Object.assign(h.env, overrides);
    const body = (await (await get(h, "/api/config")).json()) as ConfigResponse;
    expect(body.requests_enabled).toBe(false);
  });

  it("allows only GET and HEAD", async () => {
    expect((await get(h, "/api/config", { method: "POST" })).status).toBe(405);
  });
});

describe("GET /api/packages/<file>", () => {
  it("proxies data branch files as JSON and caches them", async () => {
    const response = await get(h, "/api/packages/names-release.json");
    expectApiHeaders(response, "public, max-age=3600");
    expect(((await response.json()) as { names: string[] }).names).toEqual(RELEASE_NAMES);
    const [call] = h.upstream.calls;
    expect(call?.url.href).toBe(
      "https://raw.githubusercontent.com/biocpkgcontainers/biocpkgcontainers/data/names-release.json",
    );

    const again = await get(h, "/api/packages/names-release.json");
    expectApiHeaders(again, "public, max-age=3600");
    expect(((await again.json()) as { names: string[] }).names).toEqual(RELEASE_NAMES);
    expect(h.upstream.calls).toHaveLength(1);
  });

  it.each(["index-release.json", "deps-devel.json", "names-devel.json", "meta.json"])("allows %s", async (file) => {
    h.upstream.data.set(file, { schema: 1 });
    expect((await get(h, `/api/packages/${file}`)).status).toBe(200);
  });

  it.each([
    "names-stable.json",
    "index-release.json.bak",
    "INDEX-release.json",
    "..%2Fmeta.json",
    "%2e%2e",
    "meta.json%00",
    "secrets.json",
  ])("refuses %s without contacting upstream", async (file) => {
    const response = await get(h, `/api/packages/${file}`);
    expect(response.status).toBe(404);
    expect(h.upstream.calls).toEqual([]);
  });

  it("refuses nested paths", async () => {
    expect((await get(h, "/api/packages/a/meta.json")).status).toBe(404);
    expect(h.upstream.calls).toEqual([]);
  });

  it("returns 404 when the file is not published", async () => {
    h.upstream.data.delete("deps-devel.json");
    expect((await get(h, "/api/packages/deps-devel.json")).status).toBe(404);
  });

  it("returns 502 for upstream failures and does not cache them", async () => {
    h.upstream.intercept(() => new Response("upstream detail", { status: 500 }));
    const response = await get(h, "/api/packages/meta.json");
    expect(response.status).toBe(502);
    expect(JSON.stringify(await response.json())).not.toContain("upstream detail");
    expect(h.cache.entries.size).toBe(0);
    expect(assets().paths).toEqual(["/data/meta.json"]);
  });

  it("does not read the snapshot while upstream answers", async () => {
    assets().files.set("/data/meta.json", SNAPSHOT);
    const response = await get(h, "/api/packages/meta.json");
    expect(response.headers.get("x-bpc-source")).toBeNull();
    expect(assets().paths).toEqual([]);
  });

  it.each<[string, () => Response]>([
    ["fails", () => new Response("down", { status: 503 })],
    ["does not have the file", () => new Response("404: Not Found", { status: 404 })],
    ["answers with another success status", () => new Response(null, { status: 204 })],
    [
      "is unreachable",
      () => {
        throw new TypeError("fetch failed");
      },
    ],
  ])("serves the deployed snapshot for five minutes when upstream %s", async (_label, fail) => {
    assets().files.set("/data/meta.json", SNAPSHOT);
    h.upstream.intercept((call) => (call.url.hostname === "raw.githubusercontent.com" ? fail() : undefined));
    const response = await get(h, "/api/packages/meta.json");
    expect(response.status).toBe(200);
    expectApiHeaders(response, "public, max-age=300");
    expect(response.headers.get("x-bpc-source")).toBe("snapshot");
    expect(await response.json()).toEqual(SNAPSHOT);
    expect(assets().paths).toEqual(["/data/meta.json"]);

    const again = await get(h, "/api/packages/meta.json");
    expect(again.headers.get("x-bpc-source")).toBe("snapshot");
    expect(await again.json()).toEqual(SNAPSHOT);
    expect(h.upstream.calls).toHaveLength(1);
  });

  it("returns 404 when neither upstream nor the snapshot has the file", async () => {
    h.upstream.data.delete("deps-devel.json");
    expect((await get(h, "/api/packages/deps-devel.json")).status).toBe(404);
    expect(assets().paths).toEqual(["/data/deps-devel.json"]);
  });
});

describe("scheduled", () => {
  const controller = { scheduledTime: 0, cron: "23 3 * * *", noRetry() {} } as ScheduledController;

  it("re-enables the scheduled workflows", async () => {
    const ctx = new FakeContext();
    await h.worker.scheduled(controller, h.env, ctx.context);
    await ctx.settle();
    const enabled = h.upstream.callsTo("PUT", /\/enable$/).map((call) => call.url.pathname);
    expect(enabled.sort()).toEqual([
      "/repos/biocpkgcontainers/biocpkgcontainers/actions/workflows/build.yml/enable",
      "/repos/biocpkgcontainers/biocpkgcontainers/actions/workflows/index.yml/enable",
    ]);
    expect(h.upstream.callsTo("POST", /\/access_tokens$/).map((call) => call.body)).toEqual([
      { repositories: ["biocpkgcontainers"], permissions: { actions: "write" } },
    ]);
  });

  it("does nothing without the GitHub App", async () => {
    h.env.GITHUB_APP_PRIVATE_KEY = undefined;
    const ctx = new FakeContext();
    await h.worker.scheduled(controller, h.env, ctx.context);
    await ctx.settle();
    expect(h.upstream.calls).toEqual([]);
  });

  it("logs failures without throwing", async () => {
    h.upstream.intercept((call) =>
      call.url.pathname.endsWith("/enable") ? new Response("{}", { status: 403 }) : undefined,
    );
    const ctx = new FakeContext();
    await h.worker.scheduled(controller, h.env, ctx.context);
    await expect(ctx.settle()).resolves.toBeUndefined();
    expect(console.error).toHaveBeenCalledWith(expect.stringContaining("enable_workflows_failed"));
  });
});
