import { REGISTRY } from "./project";

export interface Env {
  ASSETS: Fetcher;
  REQUEST_LIMITER: RateLimit;
  GLOBAL_LIMITER: RateLimit;
  READ_LIMITER: RateLimit;
  GLOBAL_READ_LIMITER: RateLimit;
  IMAGE_LIMITER: RateLimit;
  GLOBAL_IMAGE_LIMITER: RateLimit;
  GITHUB_OWNER: string;
  BUILDER_REPO: string;
  COMBOS_REPO: string;
  BUILDER_BRANCH: string;
  COMBOS_BRANCH: string;
  BUILD_WORKFLOW: string;
  ALLOWED_ORIGINS: string;
  /** "1" also accepts requests from http://localhost:<port>. */
  ALLOW_LOCALHOST?: string;
  TURNSTILE_SITEKEY: string;
  GITHUB_APP_CLIENT_ID: string;
  GITHUB_APP_PRIVATE_KEY?: string;
  TURNSTILE_SECRET?: string;
  /** Holds the daily count of new combos; without it, new combos are not limited. */
  STATE?: KVNamespace;
  /** Most new combos accepted per UTC day, as a decimal integer. */
  DAILY_NEW_COMBOS?: string;
}

const LOCALHOST_ORIGIN_RE = /^http:\/\/localhost(?::\d{1,5})?$/;

export function appConfigured(env: Env): boolean {
  return Boolean(env.GITHUB_APP_CLIENT_ID && env.GITHUB_APP_PRIVATE_KEY);
}

export function requestsEnabled(env: Env): boolean {
  return appConfigured(env) && Boolean(env.TURNSTILE_SITEKEY && env.TURNSTILE_SECRET);
}

export function allowedOrigins(env: Env): string[] {
  return env.ALLOWED_ORIGINS.split(",")
    .map((origin) => origin.trim())
    .filter((origin) => origin.length > 0);
}

export function isAllowedOrigin(env: Env, origin: string | null): boolean {
  if (origin === null) {
    return false;
  }
  if (allowedOrigins(env).includes(origin)) {
    return true;
  }
  return env.ALLOW_LOCALHOST === "1" && LOCALHOST_ORIGIN_RE.test(origin);
}

/** Hostnames a Turnstile token may have been issued for. */
export function turnstileHostnames(env: Env): string[] {
  const hostnames = allowedOrigins(env).flatMap((origin) => {
    try {
      return [new URL(origin).hostname];
    } catch {
      return [];
    }
  });
  return env.ALLOW_LOCALHOST === "1" ? [...hostnames, "localhost"] : hostnames;
}

/** Registry namespace of every image, such as `ghcr.io/biocpkgcontainers`. */
export function registryNamespace(env: Env): string {
  return `${REGISTRY}/${env.GITHUB_OWNER.toLowerCase()}`;
}
