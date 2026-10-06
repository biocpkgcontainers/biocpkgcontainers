import { describe, expect, it } from "vitest";
import { githubUrl } from "./urls";

describe("githubUrl", () => {
  it("accepts https links to github.com", () => {
    expect(githubUrl("https://github.com/biocpkgcontainers/combos/pull/12")).toBe(
      "https://github.com/biocpkgcontainers/combos/pull/12",
    );
  });

  it.each([
    "javascript:alert(1)",
    "http://github.com/x",
    "https://github.com.evil.example/x",
    "https://evil.example/github.com",
    "https://user:pass@github.com/x",
    "//github.com/x",
    "",
    null,
    42,
  ])("rejects %j", (value) => {
    expect(githubUrl(value)).toBeNull();
  });
});
