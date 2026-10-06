import { compareCodePoints } from "../shared/spec";
import type { Branch, BranchMeta, IndexFileName } from "../shared/types";
import type { Env } from "./env";
import { USER_AGENT } from "./github";
import { ApiFailure, apiHeaders, logError } from "./http";
import { DATA_BRANCH } from "./project";

export const DATA_FILE_RE = /^(?:(?:index|deps|names)-(?:devel|release)\.json|meta\.json)$/;
export const DATA_CACHE_CONTROL = "public, max-age=3600";
export const SNAPSHOT_CACHE_CONTROL = "public, max-age=300";

const SNAPSHOT_DIR = "/data";
const PARSED_TTL_MS = 10 * 60 * 1000;
const TIMEOUT_MS = 10_000;
const VERSION_RE = /^\d+\.\d+$/;
const DATA_UNAVAILABLE = "package index is unavailable; try again later";

export function isDataFile(file: string): file is IndexFileName {
  return DATA_FILE_RE.test(file);
}

function rawUrl(env: Env, file: IndexFileName): string {
  const owner = encodeURIComponent(env.GITHUB_OWNER);
  const repo = encodeURIComponent(env.BUILDER_REPO);
  return `https://raw.githubusercontent.com/${owner}/${repo}/${DATA_BRANCH}/${file}`;
}

/** The cache entry is keyed by the public URL of the file, so the proxy and validation share it. */
function cacheKey(origin: string, file: IndexFileName): Request {
  return new Request(`${origin}/api/packages/${file}`);
}

/** The copy of a data file deployed with the site's assets, if there is one. */
async function snapshotFile(env: Env, origin: string, file: IndexFileName): Promise<Response | null> {
  let snapshot: Response;
  try {
    snapshot = await env.ASSETS.fetch(new Request(`${origin}${SNAPSHOT_DIR}/${file}`));
  } catch (error) {
    logError("data_snapshot_unreadable", { file, error: String(error) });
    return null;
  }
  // The single-page-application fallback answers a missing asset with the HTML shell.
  const type = snapshot.headers.get("content-type")?.toLowerCase() ?? "";
  if (snapshot.status !== 200 || !type.startsWith("application/json")) {
    await snapshot.body?.cancel();
    return null;
  }
  return snapshot;
}

/**
 * A data branch file as a cacheable JSON response. Responses come from the Cache API
 * when present; otherwise from raw.githubusercontent.com, stored for an hour. When that
 * fails, the snapshot deployed with the site is served and stored for five minutes.
 */
export async function dataFile(
  env: Env,
  ctx: ExecutionContext,
  origin: string,
  file: IndexFileName,
): Promise<Response> {
  const cache = caches.default;
  const key = cacheKey(origin, file);
  const hit = await cache.match(key);
  if (hit) {
    return hit;
  }
  let upstream: Response | null = null;
  try {
    upstream = await fetch(rawUrl(env, file), {
      headers: { "user-agent": USER_AGENT },
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
  } catch (error) {
    logError("data_unreachable", { file, error: String(error) });
  }
  let response: Response;
  if (upstream?.status === 200) {
    response = new Response(upstream.body, { headers: apiHeaders(DATA_CACHE_CONTROL) });
  } else {
    if (upstream !== null) {
      if (upstream.status !== 404) {
        logError("data_error", { file, status: upstream.status });
      }
      await upstream.body?.cancel();
    }
    const snapshot = await snapshotFile(env, origin, file);
    if (snapshot === null) {
      if (upstream?.status === 404) {
        throw new ApiFailure(404, "file not found");
      }
      throw new ApiFailure(502, DATA_UNAVAILABLE);
    }
    response = new Response(snapshot.body, {
      headers: apiHeaders(SNAPSHOT_CACHE_CONTROL, { "x-bpc-source": "snapshot" }),
    });
  }
  ctx.waitUntil(cache.put(key, response.clone()));
  return response;
}

interface Parsed<T> {
  expires: number;
  value: T;
}

const parsed = new Map<string, Parsed<unknown>>();

async function parsedDataFile<T>(
  env: Env,
  ctx: ExecutionContext,
  origin: string,
  file: IndexFileName,
  parse: (raw: unknown) => T,
): Promise<T> {
  const now = Date.now();
  const cached = parsed.get(file) as Parsed<T> | undefined;
  if (cached && cached.expires > now) {
    return cached.value;
  }
  const response = await dataFile(env, ctx, origin, file);
  let value: T;
  try {
    value = parse(await response.json());
  } catch (error) {
    logError("data_invalid", { file, error: String(error) });
    throw new ApiFailure(502, DATA_UNAVAILABLE);
  }
  parsed.set(file, { expires: now + PARSED_TTL_MS, value });
  return value;
}

export interface BranchNames extends BranchMeta {
  /** Package names in code-point order. */
  names: readonly string[];
}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function parseBranchMeta(raw: unknown): BranchMeta {
  if (!isObject(raw) || typeof raw.bioc_version !== "string" || !VERSION_RE.test(raw.bioc_version)) {
    throw new TypeError("bioc_version is missing or invalid");
  }
  if (typeof raw.bioc2u !== "boolean") {
    throw new TypeError("bioc2u is missing");
  }
  return { bioc_version: raw.bioc_version, bioc2u: raw.bioc2u };
}

function parseNames(raw: unknown): BranchNames {
  if (!isObject(raw) || raw.schema !== 1 || !Array.isArray(raw.names)) {
    throw new TypeError("not a names file");
  }
  const names: unknown[] = raw.names;
  let sorted = true;
  for (let i = 0; i < names.length; i++) {
    const name = names[i];
    if (typeof name !== "string") {
      throw new TypeError("names must be strings");
    }
    if (i > 0 && compareCodePoints(names[i - 1] as string, name) >= 0) {
      sorted = false;
    }
  }
  const list = names as string[];
  return {
    ...parseBranchMeta(raw),
    names: sorted ? list : [...new Set(list)].sort(compareCodePoints),
  };
}

function parseMeta(raw: unknown): Partial<Record<Branch, BranchMeta>> {
  if (!isObject(raw) || !isObject(raw.branches)) {
    throw new TypeError("not a meta file");
  }
  const meta: Partial<Record<Branch, BranchMeta>> = {};
  for (const branch of ["devel", "release"] as const) {
    if (raw.branches[branch] !== undefined) {
      meta[branch] = parseBranchMeta(raw.branches[branch]);
    }
  }
  return meta;
}

/** Installable package names of a branch, parsed once per isolate and kept for ten minutes. */
export function branchNames(env: Env, ctx: ExecutionContext, origin: string, branch: Branch): Promise<BranchNames> {
  return parsedDataFile(env, ctx, origin, `names-${branch}.json`, parseNames);
}

export function branchVersions(
  env: Env,
  ctx: ExecutionContext,
  origin: string,
): Promise<Partial<Record<Branch, BranchMeta>>> {
  return parsedDataFile(env, ctx, origin, "meta.json", parseMeta);
}

/** Binary search over names in code-point order. */
export function hasName(names: readonly string[], name: string): boolean {
  let low = 0;
  let high = names.length - 1;
  while (low <= high) {
    const mid = (low + high) >>> 1;
    const order = compareCodePoints(names[mid] as string, name);
    if (order === 0) {
      return true;
    }
    if (order < 0) {
      low = mid + 1;
    } else {
      high = mid - 1;
    }
  }
  return false;
}
