import { describe, expect, it } from "vitest";
import { dailyLimitMessage } from "./quota";

describe("dailyLimitMessage", () => {
  it("says when the limit resets", () => {
    expect(dailyLimitMessage(Date.UTC(2026, 9, 6, 18, 50))).toBe(
      "The daily limit of new combinations has been reached. Try again after 00:00 UTC, in about 5 hours.",
    );
    expect(dailyLimitMessage(Date.UTC(2026, 9, 6, 22, 40))).toMatch(/in about 1 hour\.$/);
    expect(dailyLimitMessage(Date.UTC(2026, 9, 6, 23, 45))).toMatch(/in less than an hour\.$/);
  });
});
