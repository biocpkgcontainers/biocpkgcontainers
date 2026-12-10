import type { ConfigResponse } from "../../../src/shared/types";

/** Whether the site takes combination requests: they need the request service and a Turnstile widget. */
export function requestsOpen(config: Pick<ConfigResponse, "requests_enabled" | "turnstile_sitekey">): boolean {
  return config.requests_enabled && config.turnstile_sitekey !== "";
}
