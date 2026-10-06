import { describe, expect, it } from "vitest";
import { aliasFileText, comboFileText, comboId, normalize } from "../shared/spec";
import type { Target } from "../shared/types";
import { decodeContent, encodeContent, gitBlobSha } from "./encoding";
import fixtures from "./test/python-format.json";

describe("combos repository files match the Python formatter", () => {
  it.each(fixtures.specs.map((f) => [f.id, f] as const))("specs/%s.json", async (id, fixture) => {
    expect(await comboId(fixture.spec)).toBe(id);
    expect(comboFileText(normalize(fixture.spec), fixture.targets as Target[])).toBe(fixture.text);
  });

  it.each(fixtures.aliases.map((f) => [f.combo, f] as const))("alias file for %s", async (combo, fixture) => {
    expect(aliasFileText(combo)).toBe(fixture.text);
    expect(await gitBlobSha(fixture.text)).toBe(fixture.blob_sha);
  });
});

describe("contents API encoding", () => {
  it("round-trips UTF-8 text through base64", () => {
    const text = fixtures.specs[0]!.text;
    expect(decodeContent(encodeContent(text))).toBe(text);
    expect(decodeContent("w6l0w6kK")).toBe("été\n");
    expect(encodeContent("été\n")).toBe("w6l0w6kK");
  });

  it("ignores the line breaks GitHub inserts", () => {
    const encoded = encodeContent("x".repeat(200));
    expect(decodeContent(encoded.replace(/(.{60})/g, "$1\n"))).toBe("x".repeat(200));
  });

  it("rejects malformed base64", () => {
    expect(() => decodeContent("not*base64")).toThrow();
  });
});
