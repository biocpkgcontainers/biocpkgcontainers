import type { ConfigResponse } from "../shared/types";
import { registryNamespace, requestsEnabled, type Env } from "./env";
import { jsonResponse } from "./http";
import { IMAGE_TEMPLATES, LIMITS } from "./project";

const CONFIG_CACHE_CONTROL = "public, max-age=300";

export function handleConfig(env: Env): Response {
  const body: ConfigResponse = {
    requests_enabled: requestsEnabled(env),
    turnstile_sitekey: env.TURNSTILE_SITEKEY,
    registry: registryNamespace(env),
    images: IMAGE_TEMPLATES,
    limits: LIMITS,
    builder_repo: `${env.GITHUB_OWNER}/${env.BUILDER_REPO}`,
    combos_repo: `${env.GITHUB_OWNER}/${env.COMBOS_REPO}`,
  };
  return jsonResponse(body, CONFIG_CACHE_CONTROL);
}
