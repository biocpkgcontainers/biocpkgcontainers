import { describe, expect, it } from "vitest";
import { validateAlias } from "../../../src/shared/spec";
import { checkAlias } from "./alias";

describe("custom name field", () => {
  it("is empty when nothing is typed", () => {
    expect(checkAlias("")).toEqual({ status: "empty" });
  });

  it.each(["rnaseq-tools", "abc", "a1-b2-c3", "x".repeat(40)])("accepts %s", (value) => {
    expect(checkAlias(value)).toEqual({ status: "valid", alias: value });
  });

  it.each([
    ["ab", "Use at least 3 characters."],
    ["x".repeat(41), "Use at most 40 characters."],
    ["RNAseq", "Use lowercase letters only."],
    ["rna_seq", "Use only lowercase letters, digits and hyphens."],
    ["rna seq", "Use only lowercase letters, digits and hyphens."],
    ["-rnaseq", "Start and end with a letter or digit."],
    ["rnaseq-", "Start and end with a letter or digit."],
    ["rna--seq", "Use single hyphens only."],
    ["0123456789abcdef", "Alias must not look like a combo id."],
    ["release", "Alias 'release' is reserved."],
    ["bioc2u-tools", "Alias must not start with 'bioc2u-'."],
  ])("rejects %s", (value, message) => {
    expect(checkAlias(value)).toEqual({ status: "invalid", message });
  });

  it("agrees with the shared validator on every verdict", () => {
    const samples = ["abc", "ABC", "a-b", "a--b", "-ab", "ab-", "latest", "combo", "deadbeef0000", "deadbeef00000000", "ok-name-1", "é-name"];
    for (const value of samples) {
      let valid = true;
      try {
        validateAlias(value);
      } catch {
        valid = false;
      }
      expect(checkAlias(value).status === "valid").toBe(valid);
    }
  });
});
