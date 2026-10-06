import { ApiFailure, logError } from "./http";

export const GITHUB_API = "https://api.github.com";
export const GITHUB_API_VERSION = "2026-03-10";
export const USER_AGENT = "biocpkgcontainers";

const MAX_RETRIES = 2;
const MAX_RETRY_WAIT_SECONDS = 3;
/** GitHub asks clients to wait at least a minute after a secondary limit without retry-after. */
const SECONDARY_LIMIT_WAIT_SECONDS = 60;
const TIMEOUT_MS = 10_000;
const LOGGED_BODY_CHARS = 500;

export const UPSTREAM_FAILED = "GitHub request failed; try again later";
export const UPSTREAM_BUSY = "GitHub is rate limiting requests; try again in a few minutes";

export interface GitHubResponse<T = unknown> {
  status: number;
  data: T;
}

export interface RequestOptions {
  body?: unknown;
  /** Statuses returned to the caller; any other status is an upstream failure. */
  expect?: readonly number[];
}

/** Path of a repository endpoint; every segment is percent-encoded. */
export function repoPath(owner: string, repo: string, ...segments: string[]): string {
  return ["/repos", owner, repo, ...segments].map((s, i) => (i === 0 ? s : encodeURIComponent(s))).join("/");
}

function retryDelaySeconds(response: Response, body: string, now: number): number | null {
  if (response.status !== 403 && response.status !== 429) {
    return null;
  }
  const retryAfter = response.headers.get("retry-after");
  if (retryAfter !== null && /^\d+$/.test(retryAfter)) {
    return Number(retryAfter);
  }
  if (response.headers.get("x-ratelimit-remaining") === "0") {
    const reset = Number(response.headers.get("x-ratelimit-reset"));
    if (!Number.isFinite(reset) || reset <= 0) {
      return SECONDARY_LIMIT_WAIT_SECONDS;
    }
    return Math.max(0, Math.ceil(reset - now / 1000));
  }
  if (response.status === 429 || /secondary rate limit/i.test(body)) {
    return SECONDARY_LIMIT_WAIT_SECONDS;
  }
  return null;
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

export class GitHub {
  constructor(private readonly authorization: string) {}

  static withToken(token: string): GitHub {
    return new GitHub(`Bearer ${token}`);
  }

  async request<T = unknown>(method: string, path: string, options: RequestOptions = {}): Promise<GitHubResponse<T>> {
    const expected = options.expect ?? [200];
    const init: RequestInit = {
      method,
      headers: {
        accept: "application/vnd.github+json",
        authorization: this.authorization,
        "user-agent": USER_AGENT,
        "x-github-api-version": GITHUB_API_VERSION,
        ...(options.body === undefined ? {} : { "content-type": "application/json" }),
      },
      body: options.body === undefined ? undefined : JSON.stringify(options.body),
    };
    for (let attempt = 0; ; attempt++) {
      let response: Response;
      let text: string;
      try {
        response = await fetch(`${GITHUB_API}${path}`, { ...init, signal: AbortSignal.timeout(TIMEOUT_MS) });
        text = await response.text();
      } catch (error) {
        logError("github_unreachable", { method, path, error: String(error) });
        throw new ApiFailure(502, UPSTREAM_FAILED);
      }
      const wait = retryDelaySeconds(response, text, Date.now());
      if (wait !== null) {
        if (attempt < MAX_RETRIES && wait <= MAX_RETRY_WAIT_SECONDS) {
          await sleep(wait * 1000);
          continue;
        }
        logError("github_rate_limited", { method, path, status: response.status, wait });
        throw new ApiFailure(503, UPSTREAM_BUSY);
      }
      if (!expected.includes(response.status)) {
        logError("github_error", { method, path, status: response.status, body: text.slice(0, LOGGED_BODY_CHARS) });
        throw new ApiFailure(502, UPSTREAM_FAILED);
      }
      return { status: response.status, data: parseBody(text, method, path) as T };
    }
  }
}

function parseBody(text: string, method: string, path: string): unknown {
  if (text.length === 0) {
    return null;
  }
  try {
    return JSON.parse(text);
  } catch {
    logError("github_invalid_json", { method, path, body: text.slice(0, LOGGED_BODY_CHARS) });
    throw new ApiFailure(502, UPSTREAM_FAILED);
  }
}
