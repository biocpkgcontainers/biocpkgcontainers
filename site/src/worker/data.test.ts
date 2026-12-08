import { describe, expect, it } from "vitest";
import { compareCodePoints } from "../shared/spec";
import { hasName, isDataFile } from "./data";
import { branchTags, comboImages } from "./images";
import { testEnv } from "./test/fakes";

describe("hasName", () => {
  const names = ["A4", "Biobase", "DESeq2", "Zelig", "a4", "abc.data", "data.table", "limma"];

  it("finds every listed name", () => {
    expect([...names].sort(compareCodePoints)).toEqual(names);
    names.forEach((name) => expect(hasName(names, name)).toBe(true));
  });

  it.each(["AA", "deseq2", "Zzz", "", "0", "limmaa", "~"])("does not find %j", (name) => {
    expect(hasName(names, name)).toBe(false);
  });

  it("handles empty and single-name lists", () => {
    expect(hasName([], "a4")).toBe(false);
    expect(hasName(["a4"], "a4")).toBe(true);
  });

  it("searches a large list", () => {
    const large = Array.from({ length: 30_000 }, (_, i) => `pkg${String(i).padStart(5, "0")}`);
    expect(hasName(large, "pkg12345")).toBe(true);
    expect(hasName(large, "pkg30000")).toBe(false);
  });
});

describe("isDataFile", () => {
  const accepted = [
    "index-release.json",
    "index-devel.json",
    "deps-release.json",
    "deps-devel.json",
    "names-release.json",
    "names-devel.json",
    "meta.json",
  ];
  const rejected = ["index.json", "meta.json.gz", "names-release.json/", "names-3.23.json", " meta.json"];

  it.each(accepted)("accepts %s", (file) => expect(isDataFile(file)).toBe(true));
  it.each(rejected)("rejects %j", (file) => expect(isDataFile(file)).toBe(false));
});

describe("image references", () => {
  const env = testEnv("unused");
  const versions = { release: { bioc_version: "3.23", bioc2u: true }, devel: { bioc_version: "3.24", bioc2u: false } };

  it("uses the release branch tag and the symbolic tags", () => {
    expect(branchTags("release", versions)).toEqual(["3.23", "RELEASE_3_23", "release"]);
    expect(branchTags("devel", versions)).toEqual(["devel"]);
  });

  it("omits templated tags while the version is unknown", () => {
    expect(branchTags("release", {})).toEqual(["release"]);
  });

  it("lowercases ids and owner", () => {
    const target = { branch: "devel", variant: "bioc2u" } as const;
    const images = comboImages({ ...env, GITHUB_OWNER: "BiocPkgContainers" }, ["Mixed-Alias"], [target], versions);
    expect(images).toEqual([{ ...target, refs: ["ghcr.io/biocpkgcontainers/combo-bioc2u-mixed-alias:devel"] }]);
  });
});
