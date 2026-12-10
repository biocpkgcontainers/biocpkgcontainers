import { describe, expect, it } from "vitest";
import { requestsOpen } from "./requests";

describe("requestsOpen", () => {
  it("needs the request service and a Turnstile site key", () => {
    expect(requestsOpen({ requests_enabled: true, turnstile_sitekey: "0x4AAA" })).toBe(true);
    expect(requestsOpen({ requests_enabled: false, turnstile_sitekey: "0x4AAA" })).toBe(false);
    expect(requestsOpen({ requests_enabled: true, turnstile_sitekey: "" })).toBe(false);
  });
});
