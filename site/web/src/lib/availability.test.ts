import { describe, expect, it } from "vitest";
import { ApiFailure } from "../api";
import { availabilityOf } from "./availability";

const REF = "ghcr.io/biocpkgcontainers/deseq2:3.24";

describe("availabilityOf", () => {
  it("is checking until the status loads", () => {
    expect(availabilityOf({ status: "idle" })).toBe("checking");
    expect(availabilityOf({ status: "loading" })).toBe("checking");
  });

  it("follows the probe of the image", () => {
    expect(availabilityOf({ status: "ready", data: { ref: REF, available: true, created: null } })).toBe("available");
    expect(availabilityOf({ status: "ready", data: { ref: REF, available: false, created: null } })).toBe(
      "unavailable",
    );
  });

  it("is unknown when the check fails", () => {
    expect(availabilityOf({ status: "error", error: new ApiFailure(429, "too many requests") })).toBe("unknown");
  });
});
