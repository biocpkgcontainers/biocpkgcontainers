import type { Env } from "./env";
import { ApiFailure, logError } from "./http";

const DAY_SECONDS = 86_400;
const COUNTER_TTL_SECONDS = 2 * DAY_SECONDS;
const LIMIT_RE = /^\d{1,9}$/;

/** The counter of new combos for one UTC day. */
export interface DailyCounter {
  kv: KVNamespace;
  key: string;
  limit: number;
  /** Seconds until the counter's day ends. */
  remaining: number;
}

/** Today's counter of new combos, or null when new combos are not limited. */
export function newComboCounter(env: Env, now = Date.now()): DailyCounter | null {
  if (env.STATE === undefined) {
    return null;
  }
  const limit = env.DAILY_NEW_COMBOS?.trim() ?? "";
  if (!LIMIT_RE.test(limit)) {
    logError("daily_limit_invalid", { value: env.DAILY_NEW_COMBOS ?? null });
    return null;
  }
  const seconds = Math.floor(now / 1000);
  return {
    kv: env.STATE,
    key: `new-combos:${new Date(now).toISOString().slice(0, 10)}`,
    limit: Number(limit),
    remaining: DAY_SECONDS - (seconds % DAY_SECONDS),
  };
}

async function count(counter: DailyCounter): Promise<number> {
  const value = Number((await counter.kv.get(counter.key)) ?? 0);
  return Number.isSafeInteger(value) && value > 0 ? value : 0;
}

/** Refuses a new combo once the day's limit is reached. */
export async function checkDailyLimit(counter: DailyCounter): Promise<void> {
  if ((await count(counter)) >= counter.limit) {
    throw new ApiFailure(
      429,
      "the daily limit of new combinations has been reached; try again after 00:00 UTC",
      { "retry-after": String(counter.remaining) },
      "daily_limit",
    );
  }
}

/** Counts one new combo. KV has no atomic increment, so concurrent creations can be counted once. */
export async function countNewCombo(counter: DailyCounter): Promise<void> {
  const next = (await count(counter)) + 1;
  await counter.kv.put(counter.key, String(next), { expirationTtl: COUNTER_TTL_SECONDS });
}
