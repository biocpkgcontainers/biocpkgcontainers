import { afterEach, beforeAll, beforeEach, expect, vi } from "vitest";
import type { Env } from "../env";
import { CLIENT_IP, FakeCache, FakeContext, FakeUpstream, generateTestKey, SITE, testEnv } from "./fakes";

interface Worker {
  fetch(request: Request, env: Env, ctx: ExecutionContext): Promise<Response>;
  scheduled(controller: ScheduledController, env: Env, ctx: ExecutionContext): Promise<void>;
}

export interface Harness {
  upstream: FakeUpstream;
  env: Env;
  ctx: FakeContext;
  cache: FakeCache;
  worker: Worker;
  pem: string;
}

/**
 * Loads a fresh copy of the Worker for every test, so per-isolate caches start empty,
 * with fetch and the Cache API replaced by in-memory fakes.
 */
export function useHarness(): Harness {
  const harness = {} as Harness;

  beforeAll(async () => {
    harness.pem = (await generateTestKey()).pkcs1Pem;
  }, 60_000);

  beforeEach(async () => {
    vi.resetModules();
    harness.upstream = new FakeUpstream();
    harness.cache = new FakeCache();
    harness.ctx = new FakeContext();
    harness.env = testEnv(harness.pem);
    vi.stubGlobal("fetch", harness.upstream.fetch);
    vi.stubGlobal("caches", { default: harness.cache });
    vi.spyOn(console, "error").mockImplementation(() => {});
    harness.worker = (await import("../index")).default as unknown as Worker;
  });

  afterEach(() => {
    expect(harness.upstream.unexpected).toEqual([]);
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  return harness;
}

export async function send(harness: Harness, request: Request): Promise<Response> {
  const response = await harness.worker.fetch(request, harness.env, harness.ctx.context);
  await harness.ctx.settle();
  return response;
}

export function get(harness: Harness, path: string, init: RequestInit = {}): Promise<Response> {
  return send(harness, new Request(`${SITE}${path}`, init));
}

export function postRequest(body: unknown, headers: Record<string, string> = {}): Request {
  return new Request(`${SITE}/api/requests`, {
    method: "POST",
    headers: { origin: SITE, "content-type": "application/json", "cf-connecting-ip": CLIENT_IP, ...headers },
    body: typeof body === "string" ? body : JSON.stringify(body),
  });
}

export async function errorOf(response: Response): Promise<{ code: number; message: string }> {
  const body = (await response.json()) as { error: { code: number; message: string } };
  expect(body.error.code).toBe(response.status);
  return body.error;
}

export function expectApiHeaders(response: Response, cacheControl: string): void {
  expect(response.headers.get("content-type")).toBe("application/json");
  expect(response.headers.get("cache-control")).toBe(cacheControl);
  expect(response.headers.get("x-content-type-options")).toBe("nosniff");
  expect(response.headers.get("referrer-policy")).toBe("strict-origin-when-cross-origin");
  expect(response.headers.get("access-control-allow-origin")).toBeNull();
}
