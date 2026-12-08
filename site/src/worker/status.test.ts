import { describe, expect, it } from "vitest";
import { aliasFileText, normalize, normalizeTargets } from "../shared/spec";
import type { ComboResponse } from "../shared/types";
import { BUILDER, COMBOS, FakeLimiter, OWNER } from "./test/fakes";
import { errorOf, expectApiHeaders, get, useHarness } from "./test/harness";
import fixtures from "./test/python-format.json";

const h = useHarness();

const fixture = fixtures.specs.find((f) => f.id === "434da92b86a4178f")!;
const ID = fixture.id;
const OTHER = fixtures.specs.find((f) => f.id === "e9378fa271a8061d")!;
const REGISTRY = "ghcr.io/biocpkgcontainers";
const RUN = {
  id: 501,
  status: "completed",
  conclusion: "success",
  html_url: `https://github.com/${OWNER}/${BUILDER}/actions/runs/501`,
  created_at: "2026-10-06T10:00:00Z",
  display_title: `build combos ["${ID}"]`,
};
const IMAGE = `${OWNER}/combo-${ID}`;
const BIOC2U_IMAGE = `${OWNER}/combo-bioc2u-${ID}`;
const CREATED = "2026-10-06T09:00:00Z";

function limiter(binding: "READ_LIMITER" | "GLOBAL_READ_LIMITER"): FakeLimiter {
  return h.env[binding] as unknown as FakeLimiter;
}

function pull(number: number, alias: string, id: string, repo = `${OWNER}/${COMBOS}`) {
  return {
    number,
    state: "open" as const,
    title: `Add alias ${alias} for combo ${id}`,
    html_url: `https://github.com/${OWNER}/${COMBOS}/pull/${number}`,
    head: { ref: `alias/${alias}`, repo: { full_name: repo } },
    base: { ref: "main" },
  };
}

function seed(): void {
  h.upstream.setFile(`specs/${ID}.json`, fixture.text);
  h.upstream.setFile("aliases/.gitkeep", "");
  h.upstream.setFile("aliases/deseq-limma.json", aliasFileText(ID));
  h.upstream.setFile("aliases/other.json", aliasFileText("e9378fa271a8061d"));
  h.upstream.pulls.push(
    pull(3, "proposed-name", ID),
    pull(4, "someone-else", "e9378fa271a8061d"),
    pull(5, "from-fork", ID, "someone/combos"),
    { ...pull(6, "unrelated", ID), title: "Fix typo in README" },
  );
  h.upstream.runs.push(
    RUN,
    {
      ...RUN,
      id: 502,
      status: "in_progress",
      conclusion: null,
      display_title: `build combos ["${ID}","e9378fa271a8061d"]`,
    },
    { ...RUN, id: 503, display_title: "build sweep" },
  );
  h.upstream.ghcr.set(`${IMAGE}:devel`, {
    schemaVersion: 2,
    mediaType: "application/vnd.oci.image.index.v1+json",
    manifests: [],
    annotations: { "org.opencontainers.image.created": CREATED },
  });
  h.upstream.ghcr.set(`${IMAGE}:release`, { schemaVersion: 2, manifests: [] });
}

function ghcrCalls() {
  return h.upstream.calls.filter((call) => call.url.hostname === "ghcr.io");
}

describe("GET /api/combos/<id>", () => {
  it("describes the combo, its aliases and its builds", async () => {
    seed();
    const response = await get(h, `/api/combos/${ID}`);
    expect(response.status).toBe(200);
    expectApiHeaders(response, "public, max-age=30");
    const body = (await response.json()) as ComboResponse;
    const { display_title: _title, ...run } = RUN;
    expect(body).toEqual({
      id: ID,
      spec: normalize(fixture.spec),
      targets: normalizeTargets(fixture.targets),
      aliases: ["deseq-limma"],
      pending_aliases: [{ name: "proposed-name", pr_url: `https://github.com/${OWNER}/${COMBOS}/pull/3` }],
      images: [
        {
          branch: "devel",
          variant: "bioconductor",
          refs: [`${REGISTRY}/combo-${ID}:devel`, `${REGISTRY}/combo-deseq-limma:devel`],
          available: true,
          created: "2026-10-06T09:00:00.000Z",
        },
        {
          branch: "release",
          variant: "bioc2u",
          available: false,
          created: null,
          refs: [
            `${REGISTRY}/combo-bioc2u-${ID}:3.23`,
            `${REGISTRY}/combo-bioc2u-${ID}:RELEASE_3_23`,
            `${REGISTRY}/combo-bioc2u-${ID}:release`,
            `${REGISTRY}/combo-bioc2u-deseq-limma:3.23`,
            `${REGISTRY}/combo-bioc2u-deseq-limma:RELEASE_3_23`,
            `${REGISTRY}/combo-bioc2u-deseq-limma:release`,
          ],
        },
        {
          branch: "release",
          variant: "bioconductor",
          available: false,
          created: null,
          refs: [
            `${REGISTRY}/combo-${ID}:3.23`,
            `${REGISTRY}/combo-${ID}:RELEASE_3_23`,
            `${REGISTRY}/combo-${ID}:release`,
            `${REGISTRY}/combo-deseq-limma:3.23`,
            `${REGISTRY}/combo-deseq-limma:RELEASE_3_23`,
            `${REGISTRY}/combo-deseq-limma:release`,
          ],
        },
      ],
      runs: [run, { ...run, id: 502, status: "in_progress", conclusion: null }],
    });
    const [runs] = h.upstream.callsTo("GET", /\/actions\/workflows\/build\.yml\/runs$/);
    expect(Object.fromEntries(runs!.url.searchParams)).toEqual({ event: "workflow_dispatch", per_page: "50" });
    expect(h.upstream.writes()).toEqual([]);
  });

  it("serves repeated reads from the cache", async () => {
    seed();
    await get(h, `/api/combos/${ID}`);
    const calls = h.upstream.calls.length;
    const again = await get(h, `/api/combos/${ID}`);
    expect(again.status).toBe(200);
    expect(((await again.json()) as ComboResponse).id).toBe(ID);
    expect(h.upstream.calls.length).toBe(calls);
  });

  it("builds the status of every combo from one read of the repository-wide data", async () => {
    seed();
    h.upstream.setFile(`specs/${OTHER.id}.json`, OTHER.text);
    await get(h, `/api/combos/${ID}`);
    const calls = h.upstream.calls.length;
    const response = await get(h, `/api/combos/${OTHER.id}`);
    const github = h.upstream.calls.slice(calls).filter((call) => call.url.hostname === "api.github.com");
    expect(github.map((call) => call.url.pathname)).toEqual([
      `/repos/${OWNER}/${COMBOS}/contents/specs/${OTHER.id}.json`,
    ]);
    const body = (await response.json()) as ComboResponse;
    expect(body.aliases).toEqual(["other"]);
    expect(body.pending_aliases).toEqual([
      { name: "someone-else", pr_url: `https://github.com/${OWNER}/${COMBOS}/pull/4` },
    ]);
    expect(body.runs.map((run) => run.id)).toEqual([502]);
  });

  it("probes the first tag of each target anonymously, with one token per repository", async () => {
    seed();
    await get(h, `/api/combos/${ID}`);
    const tokens = ghcrCalls().filter((call) => call.url.pathname === "/token");
    expect(tokens.map((call) => call.url.href).sort()).toEqual([
      `https://ghcr.io/token?service=ghcr.io&scope=repository:${IMAGE}:pull`,
      `https://ghcr.io/token?service=ghcr.io&scope=repository:${BIOC2U_IMAGE}:pull`,
    ]);
    const manifests = ghcrCalls().filter((call) => call.url.pathname !== "/token");
    expect(manifests.map((call) => call.url.pathname).sort()).toEqual([
      `/v2/${IMAGE}/manifests/3.23`,
      `/v2/${IMAGE}/manifests/devel`,
    ]);
    for (const call of manifests) {
      expect(call.method).toBe("GET");
      expect(call.headers.get("authorization")).toBe(`Bearer anonymous:${IMAGE}`);
      expect(call.headers.get("accept")?.split(", ").sort()).toEqual([
        "application/vnd.docker.distribution.manifest.list.v2+json",
        "application/vnd.docker.distribution.manifest.v2+json",
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.oci.image.manifest.v1+json",
      ]);
    }
    for (const call of ghcrCalls()) {
      expect(call.headers.get("user-agent")).toBe("biocpkgcontainers");
    }
  });

  it("reports an image without a creation annotation as available with no creation time", async () => {
    seed();
    h.upstream.ghcr.set(`${IMAGE}:3.23`, {
      schemaVersion: 2,
      mediaType: "application/vnd.docker.distribution.manifest.v2+json",
    });
    const body = (await (await get(h, `/api/combos/${ID}`)).json()) as ComboResponse;
    const release = body.images.find((image) => image.branch === "release" && image.variant === "bioconductor");
    expect(release).toMatchObject({ available: true, created: null });
  });

  it.each<[string, () => Response]>([
    ["an error status", () => new Response("down", { status: 503 })],
    ["an unreadable token", () => new Response("not json")],
    [
      "a network failure",
      () => {
        throw new TypeError("fetch failed");
      },
    ],
  ])("reports images as unavailable when the registry returns %s", async (_label, fail) => {
    seed();
    h.upstream.intercept((call) => (call.url.hostname === "ghcr.io" ? fail() : undefined));
    const response = await get(h, `/api/combos/${ID}`);
    expect(response.status).toBe(200);
    const body = (await response.json()) as ComboResponse;
    expect(body.images.map((image) => [image.available, image.created])).toEqual([
      [false, null],
      [false, null],
      [false, null],
    ]);
    expect(console.error).toHaveBeenCalledWith(expect.stringContaining("ghcr_probe_failed"));
  });

  it("caches a 404 for an unknown combo without letting browsers store it", async () => {
    const response = await get(h, "/api/combos/0123456789abcdef");
    expect(response.status).toBe(404);
    expectApiHeaders(response, "no-store");
    const calls = h.upstream.calls.length;
    const again = await get(h, "/api/combos/0123456789abcdef");
    expect(again.status).toBe(404);
    expectApiHeaders(again, "no-store");
    expect((await errorOf(again)).message).toBe("combo not found");
    expect(h.upstream.calls.length).toBe(calls);
  });

  it.each([
    "0123456789ABCDEF",
    "0123456789abcde",
    "0123456789abcdef0",
    "0123456789ab",
    "not-an-id",
    "..%2F..%2Fsecret",
  ])("rejects the id %s", async (id) => {
    const response = await get(h, `/api/combos/${id}`);
    expect(response.status).toBe(400);
    expect((await errorOf(response)).message).not.toContain(id);
    expect(h.upstream.calls).toEqual([]);
  });

  it("returns 503 when the GitHub App is not configured", async () => {
    h.env.GITHUB_APP_CLIENT_ID = "";
    expect((await get(h, `/api/combos/${ID}`)).status).toBe(503);
    expect(h.upstream.calls).toEqual([]);
  });

  it("limits reads that miss the cache by client network and globally", async () => {
    seed();
    const ipv6 = { headers: { "cf-connecting-ip": "2001:db8:1:2:aaaa::1" } };
    await get(h, `/api/combos/${ID}`, ipv6);
    await get(h, `/api/combos/${ID}`, ipv6);
    await get(h, "/api/combos/0123456789abcdef", { headers: { "cf-connecting-ip": "2001:db8:1:2:bbbb::2" } });
    expect(limiter("READ_LIMITER").keys).toEqual(["2001:db8:1:2::/64", "2001:db8:1:2::/64"]);
    expect(limiter("GLOBAL_READ_LIMITER").keys).toEqual(["global", "global"]);
  });

  it.each(["READ_LIMITER", "GLOBAL_READ_LIMITER"] as const)("returns 429 when %s refuses", async (binding) => {
    seed();
    limiter(binding).allow = false;
    const response = await get(h, `/api/combos/${ID}`);
    expect(response.status).toBe(429);
    expect(response.headers.get("retry-after")).toBe("60");
    expect(h.upstream.calls).toEqual([]);
  });

  it("does not count a client over its own limit against the global limit", async () => {
    limiter("READ_LIMITER").allow = false;
    expect((await get(h, `/api/combos/${ID}`)).status).toBe(429);
    expect(limiter("GLOBAL_READ_LIMITER").keys).toEqual([]);
  });

  it("allows only GET and HEAD", async () => {
    const response = await get(h, `/api/combos/${ID}`, { method: "DELETE" });
    expect(response.status).toBe(405);
    expect(response.headers.get("allow")).toBe("GET, HEAD");
  });
});
