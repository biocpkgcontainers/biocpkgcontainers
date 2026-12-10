import type { ImageAvailability } from "../shared/types";
import { registryNamespace, type Env } from "./env";
import { isImageRef, probeImages } from "./ghcr";
import { ApiFailure, jsonResponse } from "./http";
import { clientKey, enforceLimits } from "./limits";

const AVAILABILITY_TTL_SECONDS = 300;

export const AVAILABILITY_CACHE_CONTROL = `public, max-age=${AVAILABILITY_TTL_SECONDS}`;

/**
 * `GET /api/images?ref=<ref>`: whether an image of this project can be pulled anonymously,
 * cached for five minutes. Reads that miss the cache count against a per-client and a global limit.
 */
export async function handleImageAvailability(request: Request, env: Env, ctx: ExecutionContext): Promise<Response> {
  const url = new URL(request.url);
  const ref = url.searchParams.get("ref") ?? "";
  if (!ref.startsWith(`${registryNamespace(env)}/`) || !isImageRef(ref)) {
    throw new ApiFailure(400, "ref must be an image reference of this project");
  }
  const cache = caches.default;
  const key = new Request(`${url.origin}/api/images?ref=${encodeURIComponent(ref)}`);
  const hit = await cache.match(key);
  if (hit) {
    return hit;
  }
  await enforceLimits([
    [env.IMAGE_LIMITER, clientKey(request)],
    [env.GLOBAL_IMAGE_LIMITER, "global"],
  ]);
  const [probe] = await probeImages([ref]);
  const body: ImageAvailability = { ref, available: probe?.available ?? false, created: probe?.created ?? null };
  const response = jsonResponse(body, AVAILABILITY_CACHE_CONTROL);
  ctx.waitUntil(cache.put(key, response.clone()));
  return response;
}
