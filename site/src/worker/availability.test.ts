import { describe, expect, it } from "vitest";
import type { ImageAvailability } from "../shared/types";
import { AVAILABILITY_CACHE_CONTROL } from "./availability";
import { CLIENT_IP, FakeLimiter, OWNER } from "./test/fakes";
import { errorOf, expectApiHeaders, get, useHarness } from "./test/harness";

const h = useHarness();

const REF = `ghcr.io/${OWNER}/deseq2:3.24`;
const CREATED = "2026-12-08T09:00:00.000Z";

function limiter(binding: "IMAGE_LIMITER" | "GLOBAL_IMAGE_LIMITER"): FakeLimiter {
  return h.env[binding] as unknown as FakeLimiter;
}

function availability(ref: string): Promise<Response> {
  return get(h, `/api/images?ref=${encodeURIComponent(ref)}`, { headers: { "cf-connecting-ip": CLIENT_IP } });
}

function registryCalls(): string[] {
  return h.upstream.calls.filter((call) => call.url.hostname === "ghcr.io").map((call) => call.url.pathname);
}

describe("GET /api/images", () => {
  it("reports a public image with its creation time", async () => {
    h.upstream.ghcr.set(`${OWNER}/deseq2:3.24`, {
      schemaVersion: 2,
      annotations: { "org.opencontainers.image.created": CREATED },
    });
    const response = await availability(REF);
    expect(response.status).toBe(200);
    expectApiHeaders(response, AVAILABILITY_CACHE_CONTROL);
    expect(await response.json()).toEqual<ImageAvailability>({ ref: REF, available: true, created: CREATED });
    expect(limiter("IMAGE_LIMITER").keys).toEqual([CLIENT_IP]);
    expect(limiter("GLOBAL_IMAGE_LIMITER").keys).toEqual(["global"]);
  });

  it("reports a private or missing image as unavailable", async () => {
    h.upstream.ghcr.set(`${OWNER}/limma:devel`, { schemaVersion: 2 });
    for (const ref of [REF, `ghcr.io/${OWNER}/limma:3.24`]) {
      const response = await availability(ref);
      expect(response.status).toBe(200);
      expect(await response.json()).toEqual<ImageAvailability>({ ref, available: false, created: null });
    }
  });

  it("answers repeated reads from the cache", async () => {
    h.upstream.ghcr.set(`${OWNER}/deseq2:3.24`, { schemaVersion: 2 });
    await availability(REF);
    const calls = registryCalls().length;
    const again = await availability(REF);
    expect(await again.json()).toEqual<ImageAvailability>({ ref: REF, available: true, created: null });
    expect(registryCalls()).toHaveLength(calls);
    expect(limiter("IMAGE_LIMITER").keys).toHaveLength(1);
  });

  it.each([
    "",
    "ghcr.io/someone/deseq2:3.24",
    "docker.io/biocpkgcontainers/deseq2:3.24",
    `ghcr.io/${OWNER}/DESeq2:3.24`,
    `ghcr.io/${OWNER}/deseq2`,
    `ghcr.io/${OWNER}/deseq2:3.24/x`,
    `ghcr.io/${OWNER}/a/b:3.24`,
  ])("rejects %j without probing", async (ref) => {
    const response = await availability(ref);
    expect(response.status).toBe(400);
    expect((await errorOf(response)).message).toBe("ref must be an image reference of this project");
    expect(registryCalls()).toEqual([]);
    expect(limiter("IMAGE_LIMITER").keys).toEqual([]);
  });

  it("rejects a request without a ref", async () => {
    expect((await get(h, "/api/images")).status).toBe(400);
  });

  it("stops at the per-client limit", async () => {
    limiter("IMAGE_LIMITER").allow = false;
    expect((await availability(REF)).status).toBe(429);
    expect(limiter("GLOBAL_IMAGE_LIMITER").keys).toEqual([]);
    expect(registryCalls()).toEqual([]);
  });

  it("allows only reads", async () => {
    const response = await get(h, `/api/images?ref=${encodeURIComponent(REF)}`, { method: "POST" });
    expect(response.status).toBe(405);
    expect(response.headers.get("allow")).toBe("GET, HEAD");
  });
});
