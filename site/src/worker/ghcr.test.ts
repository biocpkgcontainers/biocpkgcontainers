import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { probeImages } from "./ghcr";

const UNAVAILABLE = { available: false, created: null };
const CREATED = "org.opencontainers.image.created";

function manifest(body: unknown, length?: number): Response {
  const text = JSON.stringify(body);
  return new Response(text, { headers: { "content-length": String(length ?? text.length) } });
}

describe("probeImages", () => {
  const fetch = vi.fn<(input: RequestInfo | URL, init?: RequestInit) => Promise<Response>>();

  beforeEach(() => {
    fetch.mockReset();
    vi.stubGlobal("fetch", fetch);
    vi.spyOn(console, "error").mockImplementation(() => {});
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it.each([
    "docker.io/biocpkgcontainers/biocpkg-combo-0123456789abcdef:devel",
    "ghcr.io/BiocPkgContainers/biocpkg-combo-0123456789abcdef:devel",
    "ghcr.io/-owner/biocpkg-combo-0123456789abcdef:devel",
    "ghcr.io/owner/a/b:devel",
    "ghcr.io/owner/name..x:devel",
    "ghcr.io/owner/Name:devel",
    `ghcr.io/owner/${"a".repeat(129)}:devel`,
    "ghcr.io/owner/name:.devel",
    "ghcr.io/owner/name:dev?el",
    "ghcr.io/owner/name:dev%2Fel",
    `ghcr.io/owner/name:${"t".repeat(129)}`,
    "ghcr.io/owner/name",
    "ghcr.io/owner/name@sha256:abc",
  ])("rejects %s without a request", async (ref) => {
    expect(await probeImages([ref])).toEqual([UNAVAILABLE]);
    expect(fetch).not.toHaveBeenCalled();
  });

  it("treats a missing reference as unavailable", async () => {
    expect(await probeImages([undefined])).toEqual([UNAVAILABLE]);
    expect(fetch).not.toHaveBeenCalled();
  });

  it("shares one token request between tags of a repository", async () => {
    fetch.mockImplementation(async (input) => {
      const url = new URL(String(input));
      return url.pathname === "/token" ? Response.json({ token: "t" }) : manifest({ schemaVersion: 2 });
    });
    const probes = await probeImages(["ghcr.io/owner/name:devel", "ghcr.io/owner/name:RELEASE_3_23"]);
    expect(probes).toEqual([
      { available: true, created: null },
      { available: true, created: null },
    ]);
    expect(fetch.mock.calls.map(([input]) => new URL(String(input)).pathname)).toEqual([
      "/token",
      "/v2/owner/name/manifests/devel",
      "/v2/owner/name/manifests/RELEASE_3_23",
    ]);
  });

  it("does not request the manifest of a repository that is not public", async () => {
    fetch.mockResolvedValue(new Response('{"errors":[{"code":"DENIED"}]}', { status: 403 }));
    expect(await probeImages(["ghcr.io/owner/name:devel"])).toEqual([UNAVAILABLE]);
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  it.each<[string, () => Response, boolean]>([
    ["a missing tag", () => new Response('{"errors":[{"code":"MANIFEST_UNKNOWN"}]}', { status: 404 }), false],
    ["an oversized manifest", () => manifest({ annotations: { [CREATED]: "2026-10-06T09:00:00Z" } }, 1 << 20), true],
    ["an invalid creation time", () => manifest({ annotations: { [CREATED]: "soon" } }), true],
  ])("reports %s without a creation time", async (_label, response, available) => {
    fetch.mockImplementation(async (input) =>
      new URL(String(input)).pathname === "/token" ? Response.json({ token: "t" }) : response(),
    );
    expect(await probeImages(["ghcr.io/owner/name:devel"])).toEqual([{ available, created: null }]);
  });

  it("reads the creation time annotated on the manifest", async () => {
    fetch.mockImplementation(async (input) =>
      new URL(String(input)).pathname === "/token"
        ? Response.json({ token: "t" })
        : manifest({ annotations: { [CREATED]: "2026-10-06T11:00:00+02:00" } }),
    );
    expect(await probeImages(["ghcr.io/owner/name:devel"])).toEqual([
      { available: true, created: "2026-10-06T09:00:00.000Z" },
    ]);
  });
});
