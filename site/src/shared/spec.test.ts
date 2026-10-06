import { describe, expect, it } from "vitest";
import vectors from "../../../tests/vectors/combo-id.json";
import {
  aliasFileText,
  canonical,
  comboFileText,
  comboId,
  isComboId,
  normalize,
  normalizeTargets,
  packageSpec,
  parseComboFile,
  SpecError,
  validateAlias,
} from "./spec";
import type { Spec } from "./types";

const entry = (name: string, deps = true, suggests = false) => ({ name, deps, suggests });
const spec = (...packages: unknown[]) => ({ schema: 1, packages });

describe("combo id vectors", () => {
  it.each(vectors.map((v) => [v.id, v] as const))("%s", async (_id, vector) => {
    expect(canonical(vector.spec)).toBe(vector.canonical);
    expect(await comboId(vector.spec)).toBe(vector.id);
  });

  it("reads a non-empty vector file", () => {
    expect(vectors.length).toBeGreaterThan(0);
  });
});

describe("normalize", () => {
  it("sorts packages by code point and keeps the flags", () => {
    const result = normalize(spec(entry("bb"), entry("Zz", false, true), entry("a.b")));
    expect(result.packages).toEqual([entry("Zz", false, true), entry("a.b"), entry("bb")]);
  });

  it("drops keys other than schema and packages", () => {
    const vector = vectors[0]!;
    expect(canonical({ ...vector.spec, targets: [], note: "x" })).toBe(vector.canonical);
  });

  it("accepts names differing only in case", () => {
    expect(normalize(spec(entry("a4"), entry("A4"))).packages.map((p) => p.name)).toEqual(["A4", "a4"]);
  });

  it("accepts the size limits", () => {
    expect(normalize(spec(entry("a".repeat(64)))).packages).toHaveLength(1);
    const many = Array.from({ length: 100 }, (_, i) => entry(`pkg${i}x`));
    expect(normalize(spec(...many)).packages).toHaveLength(100);
  });

  it.each<[string, unknown, RegExp]>([
    ["null", null, /spec must be an object/],
    ["an array", [], /spec must be an object/],
    ["a string", "spec", /spec must be an object/],
    ["no schema", { packages: [entry("ab")] }, /schema must be 1/],
    ["schema 2", { schema: 2, packages: [entry("ab")] }, /schema must be 1/],
    ["schema as text", { schema: "1", packages: [entry("ab")] }, /schema must be 1/],
    ["no packages", { schema: 1 }, /packages must list 1 to 100 entries/],
    ["packages as object", { schema: 1, packages: {} }, /packages must list 1 to 100 entries/],
    ["no entries", spec(), /packages must list 1 to 100 entries/],
    [
      "101 entries",
      spec(...Array.from({ length: 101 }, (_, i) => entry(`pkg${i}x`))),
      /packages must list 1 to 100 entries/,
    ],
    ["an entry that is not an object", spec("DESeq2"), /packages\[0\] must be an object/],
    [
      "an entry with unknown keys",
      spec({ ...entry("ab"), version: "1.0" }),
      /packages\[0\] has unknown keys: \["version"\]/,
    ],
    ["a missing name", spec({ deps: true, suggests: false }), /packages\[0\]\.name is not a valid R package name/],
    ["a numeric name", spec(entry(42 as unknown as string)), /not a valid R package name: 42/],
    ["a one-letter name", spec(entry("a")), /not a valid R package name/],
    ["a 65-character name", spec(entry("a".repeat(65))), /not a valid R package name/],
    ["a name starting with a digit", spec(entry("4a")), /not a valid R package name/],
    ["a name ending with a dot", spec(entry("ab.")), /not a valid R package name/],
    ["a name with a hyphen", spec(entry("a-b")), /not a valid R package name/],
    ["a name with an underscore", spec(entry("a_b")), /not a valid R package name/],
    ["a non-ASCII name", spec(entry("abé")), /not a valid R package name/],
    ["a name with a trailing newline", spec(entry("abc\n")), /not a valid R package name/],
    ["a missing deps flag", spec({ name: "ab", suggests: false }), /packages\[0\]\.deps must be true or false/],
    ["a numeric deps flag", spec({ name: "ab", deps: 1, suggests: false }), /deps must be true or false/],
    ["a textual suggests flag", spec({ name: "ab", deps: true, suggests: "false" }), /suggests must be true or false/],
    ["a later invalid entry", spec(entry("ab"), entry("cd"), null), /packages\[2\] must be an object/],
    ["duplicate names", spec(entry("ab"), entry("cd"), entry("ab", false)), /duplicate packages: \["ab"\]/],
  ])("rejects %s", (_label, raw, message) => {
    expect(() => normalize(raw)).toThrow(SpecError);
    expect(() => normalize(raw)).toThrow(message);
  });

  it("rejects invalid specs in canonical and comboId", async () => {
    expect(() => canonical(spec())).toThrow(SpecError);
    await expect(comboId(spec(entry("a")))).rejects.toThrow(SpecError);
  });
});

describe("packageSpec", () => {
  it("selects the package with dependencies and Suggests", async () => {
    const vector = vectors.find((v) => v.spec.packages.length === 1 && v.spec.packages[0]!.suggests);
    expect(vector).toBeDefined();
    const name = vector!.spec.packages[0]!.name;
    expect(packageSpec(name)).toEqual(spec(entry(name, true, true)));
    expect(await comboId(packageSpec(name))).toBe(vector!.id);
  });
});

describe("normalizeTargets", () => {
  it("returns unique targets sorted by branch and variant", () => {
    const targets = normalizeTargets([
      { branch: "release", variant: "bioconductor" },
      { branch: "devel", variant: "bioconductor" },
      { variant: "bioc2u", branch: "release" },
      { branch: "release", variant: "bioconductor" },
    ]);
    expect(targets).toEqual([
      { branch: "devel", variant: "bioconductor" },
      { branch: "release", variant: "bioc2u" },
      { branch: "release", variant: "bioconductor" },
    ]);
  });

  it.each<[string, unknown, RegExp]>([
    ["null", null, /targets must list 1 to 4 entries/],
    ["an object", { branch: "release", variant: "bioconductor" }, /targets must list 1 to 4 entries/],
    ["no entries", [], /targets must list 1 to 4 entries/],
    [
      "five entries, even with duplicates",
      Array.from({ length: 5 }, () => ({ branch: "release", variant: "bioconductor" })),
      /targets must list 1 to 4 entries/,
    ],
    ["a string entry", ["release/bioconductor"], /targets\[0\] must have exactly 'branch' and 'variant'/],
    ["a missing variant", [{ branch: "release" }], /targets\[0\] must have exactly 'branch' and 'variant'/],
    [
      "an extra key",
      [{ branch: "release", variant: "bioconductor", arch: "amd64" }],
      /targets\[0\] must have exactly 'branch' and 'variant'/,
    ],
    [
      "an unknown branch",
      [{ branch: "RELEASE_3_23", variant: "bioconductor" }],
      /targets\[0\] is not a known branch\/variant/,
    ],
    ["an unknown variant", [{ branch: "devel", variant: "rocker" }], /targets\[0\] is not a known branch\/variant/],
    [
      "a later invalid entry",
      [{ branch: "devel", variant: "bioconductor" }, { branch: "devel", variant: 1 }],
      /targets\[1\] is not a known branch\/variant/,
    ],
  ])("rejects %s", (_label, raw, message) => {
    expect(() => normalizeTargets(raw)).toThrow(SpecError);
    expect(() => normalizeTargets(raw)).toThrow(message);
  });
});

describe("validateAlias", () => {
  const valid = ["abc", "my-combo", "rna-seq-2026", "0123456789ag", "0123456789abcde", "a".repeat(40), "x-bioc2u", "releases"];

  it.each(valid)("accepts %s", (alias) => {
    expect(validateAlias(alias)).toBe(alias);
  });

  it.each<[unknown, RegExp]>([
    ["ab", /alias must be 3-40 lowercase letters/],
    ["a".repeat(41), /alias must be 3-40 lowercase letters/],
    ["My-combo", /alias must be 3-40 lowercase letters/],
    ["-abc", /alias must be 3-40 lowercase letters/],
    ["abc-", /alias must be 3-40 lowercase letters/],
    ["a--b", /alias must be 3-40 lowercase letters/],
    ["abc_d", /alias must be 3-40 lowercase letters/],
    ["abc\n", /alias must be 3-40 lowercase letters/],
    [42, /alias must be 3-40 lowercase letters/],
    [null, /alias must be 3-40 lowercase letters/],
    ["0123456789abcdef", /alias must not look like a combo id/],
    ["release", /alias 'release' is reserved/],
    ["devel", /alias 'devel' is reserved/],
    ["latest", /alias 'latest' is reserved/],
    ["combo", /alias 'combo' is reserved/],
    ["biocpkg", /alias 'biocpkg' is reserved/],
    ["bioc2u", /alias 'bioc2u' is reserved/],
    ["bioc2u-rnaseq", /alias must not start with 'bioc2u-'/],
  ])("rejects %j", (alias, message) => {
    expect(() => validateAlias(alias)).toThrow(SpecError);
    expect(() => validateAlias(alias)).toThrow(message);
  });
});

describe("combos repository files", () => {
  const twoPackages: Spec = { schema: 1, packages: [entry("limma", true, true), entry("DESeq2")] };
  const targets = [
    { branch: "release", variant: "bioconductor" },
    { branch: "devel", variant: "bioconductor" },
    { branch: "release", variant: "bioc2u" },
  ] as const;
  // Output of bpc.combos.format_spec_file for the same spec and targets.
  const expectedSpecFile =
    '{\n  "packages": [\n    {\n      "deps": true,\n      "name": "DESeq2",\n      "suggests": false\n    },\n' +
    '    {\n      "deps": true,\n      "name": "limma",\n      "suggests": true\n    }\n  ],\n  "schema": 1,\n' +
    '  "targets": [\n    {\n      "branch": "devel",\n      "variant": "bioconductor"\n    },\n' +
    '    {\n      "branch": "release",\n      "variant": "bioc2u"\n    },\n' +
    '    {\n      "branch": "release",\n      "variant": "bioconductor"\n    }\n  ]\n}\n';

  it("formats spec files like the Python validator", () => {
    expect(comboFileText(twoPackages, targets)).toBe(expectedSpecFile);
  });

  it("formats alias files like the Python validator", () => {
    expect(aliasFileText("434da92b86a4178f")).toBe('{\n  "combo": "434da92b86a4178f"\n}\n');
    expect(() => aliasFileText("434DA92B86A4178F")).toThrow(SpecError);
  });

  it("parses a spec file back into spec and targets", async () => {
    const parsed = parseComboFile(JSON.parse(expectedSpecFile));
    expect(await comboId(parsed)).toBe("434da92b86a4178f");
    expect(parsed.targets).toHaveLength(3);
  });

  it.each<[string, unknown]>([
    ["missing targets", { schema: 1, packages: [entry("ab")] }],
    ["unknown keys", { ...spec(entry("ab")), targets: [{ branch: "devel", variant: "bioconductor" }], id: "x" }],
    ["invalid packages", { schema: 1, packages: [], targets: [{ branch: "devel", variant: "bioconductor" }] }],
    ["a non-object", "spec"],
  ])("rejects a spec file with %s", (_label, raw) => {
    expect(() => parseComboFile(raw)).toThrow(SpecError);
  });

  it("recognises combo ids", () => {
    expect(isComboId("434da92b86a4178f")).toBe(true);
    expect(isComboId("434da92b86a4178")).toBe(false);
    expect(isComboId("434da92b86a4")).toBe(false);
    expect(isComboId("434da92b86a4178f\n")).toBe(false);
    expect(isComboId(434)).toBe(false);
  });
});
