import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { GitHub, repoPath, UPSTREAM_BUSY, UPSTREAM_FAILED } from "./github";
import { ApiFailure } from "./http";

type Reply = () => Response | Promise<Response>;

let replies: Reply[];
let requests: Request[];

beforeEach(() => {
  replies = [];
  requests = [];
  vi.stubGlobal("fetch", async (input: RequestInfo | URL, init?: RequestInit) => {
    requests.push(new Request(input as RequestInfo, init));
    const reply = replies.shift();
    if (reply === undefined) {
      throw new Error("no reply queued");
    }
    return reply();
  });
  vi.spyOn(console, "error").mockImplementation(() => {});
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function reply(status: number, body = "{}", headers: Record<string, string> = {}): Reply {
  return () => new Response(status === 204 ? null : body, { status, headers });
}

async function failure(promise: Promise<unknown>): Promise<ApiFailure> {
  const error = await promise.catch((e: unknown) => e);
  expect(error).toBeInstanceOf(ApiFailure);
  return error as ApiFailure;
}

const gh = GitHub.withToken("ghs_example");

describe("GitHub client", () => {
  it("sends the API headers and a JSON body", async () => {
    replies.push(reply(201, '{"ok":true}'));
    const result = await gh.request("POST", "/repos/o/r/pulls", { body: { title: "t" }, expect: [201] });
    expect(result).toEqual({ status: 201, data: { ok: true } });
    const [request] = requests;
    expect(request?.url).toBe("https://api.github.com/repos/o/r/pulls");
    expect(request?.headers.get("authorization")).toBe("Bearer ghs_example");
    expect(request?.headers.get("user-agent")).toBe("biocpkgcontainers");
    expect(request?.headers.get("accept")).toBe("application/vnd.github+json");
    expect(request?.headers.get("x-github-api-version")).toBe("2026-03-10");
    expect(request?.headers.get("content-type")).toBe("application/json");
    expect(await request?.json()).toEqual({ title: "t" });
  });

  it("returns empty bodies as null", async () => {
    replies.push(reply(204));
    expect(await gh.request("PUT", "/x", { expect: [204] })).toEqual({ status: 204, data: null });
  });

  it("retries after a short retry-after", async () => {
    replies.push(reply(429, "{}", { "retry-after": "0" }), reply(403, "{}", { "retry-after": "0" }), reply(200));
    expect((await gh.request("GET", "/x")).status).toBe(200);
    expect(requests).toHaveLength(3);
  });

  it("gives up after two retries", async () => {
    replies.push(...Array.from({ length: 3 }, () => reply(429, "{}", { "retry-after": "0" })));
    expect((await failure(gh.request("GET", "/x"))).status).toBe(503);
    expect(requests).toHaveLength(3);
  });

  it("does not wait for long retry-after values", async () => {
    replies.push(reply(403, "{}", { "retry-after": "120" }));
    const error = await failure(gh.request("GET", "/x"));
    expect(error.status).toBe(503);
    expect(error.message).toBe(UPSTREAM_BUSY);
    expect(requests).toHaveLength(1);
  });

  it("treats an exhausted primary limit as busy", async () => {
    const reset = String(Math.floor(Date.now() / 1000) + 600);
    replies.push(reply(403, "{}", { "x-ratelimit-remaining": "0", "x-ratelimit-reset": reset }));
    expect((await failure(gh.request("GET", "/x"))).status).toBe(503);
    expect(requests).toHaveLength(1);
  });

  it("treats a secondary limit without retry-after as busy", async () => {
    replies.push(reply(403, '{"message":"You have exceeded a secondary rate limit."}'));
    expect((await failure(gh.request("GET", "/x"))).status).toBe(503);
    expect(requests).toHaveLength(1);
  });

  it("maps other errors to 502 and logs the body", async () => {
    replies.push(reply(403, '{"message":"Resource not accessible by integration"}'));
    const error = await failure(gh.request("GET", "/x"));
    expect(error.status).toBe(502);
    expect(error.message).toBe(UPSTREAM_FAILED);
    expect(console.error).toHaveBeenCalledWith(expect.stringContaining("Resource not accessible by integration"));
  });

  it("returns expected error statuses to the caller", async () => {
    replies.push(reply(404, '{"message":"Not Found"}'));
    const result = await gh.request("GET", "/x", { expect: [200, 404] });
    expect(result).toEqual({ status: 404, data: { message: "Not Found" } });
  });

  it("maps network failures and invalid JSON to 502", async () => {
    replies.push(() => Promise.reject(new TypeError("fetch failed")));
    expect((await failure(gh.request("GET", "/x"))).status).toBe(502);
    replies.push(reply(200, "<html>"));
    expect((await failure(gh.request("GET", "/x"))).status).toBe(502);
  });
});

describe("repoPath", () => {
  it("percent-encodes each segment", () => {
    expect(repoPath("o", "r", "contents", "specs", "a b.json")).toBe("/repos/o/r/contents/specs/a%20b.json");
    expect(repoPath("o", "r", "contents", "../x")).toBe("/repos/o/r/contents/..%2Fx");
  });
});
