import { plural } from "./format";

const HOUR_MS = 3_600_000;
const DAY_MS = 24 * HOUR_MS;

/** Shown when the API refuses a new combination with `daily_limit`; the count resets at 00:00 UTC. */
export function dailyLimitMessage(now: number = Date.now()): string {
  const hours = Math.round((DAY_MS - (now % DAY_MS)) / HOUR_MS);
  const wait = hours < 1 ? "in less than an hour" : `in about ${plural(hours, "hour", "hours")}`;
  return `The daily limit of new combinations has been reached. Try again after 00:00 UTC, ${wait}.`;
}
