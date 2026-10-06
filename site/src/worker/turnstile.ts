import { turnstileHostnames, type Env } from "./env";
import { ApiFailure, logError } from "./http";

const SITEVERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify";
const TIMEOUT_MS = 10_000;

interface SiteverifyResult {
  success?: unknown;
  hostname?: unknown;
  "error-codes"?: unknown;
}

/** Whether Turnstile accepts the token and it was issued for one of our hostnames. */
export async function verifyTurnstile(env: Env, token: string, remoteIp: string | null): Promise<boolean> {
  const form = new FormData();
  form.set("secret", env.TURNSTILE_SECRET ?? "");
  form.set("response", token);
  if (remoteIp !== null) {
    form.set("remoteip", remoteIp);
  }
  let result: SiteverifyResult;
  try {
    const response = await fetch(SITEVERIFY_URL, {
      method: "POST",
      body: form,
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
    if (!response.ok) {
      throw new Error(`status ${response.status}`);
    }
    result = await response.json();
  } catch (error) {
    logError("turnstile_unreachable", { error: String(error) });
    throw new ApiFailure(502, "verification service is unavailable; try again later");
  }
  if (result.success !== true) {
    logError("turnstile_rejected", { codes: result["error-codes"] });
    return false;
  }
  if (typeof result.hostname !== "string" || !turnstileHostnames(env).includes(result.hostname)) {
    logError("turnstile_hostname", { hostname: String(result.hostname) });
    return false;
  }
  return true;
}
