import { isComboId } from "../shared/spec";
import type { ComboResponse } from "../shared/types";
import { BUILDER_PERMISSIONS, COMBOS_PERMISSIONS, repoClient } from "./app";
import { comboRuns, recentRuns } from "./builds";
import { aliasFiles, aliasRequests, approvedAliases, pendingAliases, readCombo } from "./combos";
import { branchVersions } from "./data";
import { appConfigured, type Env } from "./env";
import { probeImages } from "./ghcr";
import { ApiFailure, jsonResponse } from "./http";
import { comboImages } from "./images";
import { clientKey, enforceLimits } from "./limits";

const STATUS_TTL_SECONDS = 30;
const NOT_FOUND = "combo not found";

export const STATUS_CACHE_CONTROL = `public, max-age=${STATUS_TTL_SECONDS}`;

/** Repository-wide data that every combo's status is built from. */
export type SharedData = "aliases" | "alias-requests" | "runs";

function statusKey(origin: string, id: string): Request {
  return new Request(`${origin}/api/combos/${id}`);
}

/** These URLs are never routed, so only `shared` reads these entries. */
function sharedKey(origin: string, name: SharedData): Request {
  return new Request(`${origin}/api/status/${name}`);
}

/** Loads repository-wide data once per cache period for all combos. */
async function shared<T>(ctx: ExecutionContext, origin: string, name: SharedData, load: () => Promise<T>): Promise<T> {
  const cache = caches.default;
  const key = sharedKey(origin, name);
  const hit = await cache.match(key);
  if (hit) {
    return (await hit.json()) as T;
  }
  const value = await load();
  ctx.waitUntil(cache.put(key, jsonResponse(value, STATUS_CACHE_CONTROL)));
  return value;
}

/** Drops cached status data that a request changed, so the next status read fetches it. */
export async function forgetStatus(origin: string, id: string, changed: readonly SharedData[] = []): Promise<void> {
  const cache = caches.default;
  const keys = [statusKey(origin, id), ...changed.map((name) => sharedKey(origin, name))];
  await Promise.all(keys.map((key) => cache.delete(key)));
}

/**
 * `GET /api/combos/<id>`: the combo, its aliases, which of its images are published and its
 * recent builds, cached for 30 seconds.
 * Reads that miss the cache count against a per-client and a global limit.
 */
export async function handleComboStatus(
  request: Request,
  env: Env,
  ctx: ExecutionContext,
  id: string,
): Promise<Response> {
  if (!isComboId(id)) {
    throw new ApiFailure(400, "combo id must be 16 lowercase hexadecimal characters");
  }
  const origin = new URL(request.url).origin;
  const key = statusKey(origin, id);
  const cache = caches.default;
  const hit = await cache.match(key);
  if (hit?.status === 404) {
    throw new ApiFailure(404, NOT_FOUND);
  }
  if (hit) {
    return hit;
  }
  if (!appConfigured(env)) {
    throw new ApiFailure(503, "combo status is not available");
  }
  await enforceLimits([
    [env.READ_LIMITER, clientKey(request)],
    [env.GLOBAL_READ_LIMITER, "global"],
  ]);

  const combos = await repoClient(env, env.COMBOS_REPO, COMBOS_PERMISSIONS);
  const stored = await readCombo(combos, env, id);
  if (stored === null) {
    const missing = new Response(null, { status: 404, headers: { "cache-control": STATUS_CACHE_CONTROL } });
    ctx.waitUntil(cache.put(key, missing));
    throw new ApiFailure(404, NOT_FOUND);
  }
  const [files, requests, runs, { versions, probes }] = await Promise.all([
    shared(ctx, origin, "aliases", () => aliasFiles(combos, env)),
    shared(ctx, origin, "alias-requests", () => aliasRequests(combos, env)),
    shared(ctx, origin, "runs", async () =>
      recentRuns(await repoClient(env, env.BUILDER_REPO, BUILDER_PERMISSIONS), env),
    ),
    branchVersions(env, ctx, origin).then(async (versions) => {
      const own = comboImages(env, [id], stored.targets, versions);
      return { versions, probes: await probeImages(own.map((image) => image.refs[0])) };
    }),
  ]);
  const aliases = await approvedAliases(files, id);
  const images = comboImages(env, [id, ...aliases], stored.targets, versions);
  const body: ComboResponse = {
    id,
    spec: stored.spec,
    targets: stored.targets,
    aliases,
    pending_aliases: pendingAliases(requests, id),
    images: images.map((image, i) => ({ ...image, ...probes[i]! })),
    runs: comboRuns(runs, id),
  };
  const response = jsonResponse(body, STATUS_CACHE_CONTROL);
  ctx.waitUntil(cache.put(key, response.clone()));
  return response;
}
