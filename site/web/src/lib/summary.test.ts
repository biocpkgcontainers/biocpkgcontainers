import { describe, expect, it } from "vitest";
import { nameLookup } from "../../../src/shared/closure";
import { FLAG_UNRESOLVABLE, type DepsIndex, type PackageIndex } from "../../../src/shared/types";
import { mergeUnmet, summarizeInstall, unmetWarning } from "./summary";

// A depends on B; B depends on C; A suggests D; D depends on E; D suggests F.
const index: PackageIndex = {
  schema: 1,
  branch: "release",
  bioc_version: "3.23",
  generated: "",
  repos: ["BioCsoft"],
  packages: [
    ["Apkg", "1", 0, "", 0],
    ["Bpkg", "1", 0, "", 0],
    ["Cpkg", "1", 0, "", FLAG_UNRESOLVABLE],
    ["Dpkg", "1", 0, "", 0],
    ["Epkg", "1", 0, "", 0],
    ["Fpkg", "1", 0, "", 0],
  ],
};
const deps: DepsIndex = {
  schema: 1,
  strong: [[1], [2], [], [4], [], []],
  suggests: [[3], [], [], [5], [], []],
};
const lookup = nameLookup(index);

describe("summarizeInstall", () => {
  it("counts the package and its strong dependencies", () => {
    expect(summarizeInstall(index, deps, lookup, [{ name: "Apkg", deps: true, suggests: false }])).toEqual({
      total: 3,
      unknown: [],
      unresolvable: ["Cpkg"],
      unmet: new Map(),
    });
  });

  it("adds suggested packages with their strong dependencies but not their suggestions", () => {
    expect(summarizeInstall(index, deps, lookup, [{ name: "Apkg", deps: true, suggests: true }]).total).toBe(5);
  });

  it("installs only the package itself without dependencies", () => {
    expect(summarizeInstall(index, deps, lookup, [{ name: "Apkg", deps: false, suggests: false }])).toEqual({
      total: 1,
      unknown: [],
      unresolvable: [],
      unmet: new Map([["Apkg", ["Bpkg"]]]),
    });
  });

  it("does not report dependencies that another entry installs", () => {
    const entries = [
      { name: "Apkg", deps: false, suggests: false },
      { name: "Bpkg", deps: true, suggests: false },
    ];
    expect(summarizeInstall(index, deps, lookup, entries).unmet).toEqual(new Map());
    const bare = entries.map((entry) => ({ ...entry, deps: false }));
    expect(summarizeInstall(index, deps, lookup, bare).unmet).toEqual(new Map([["Bpkg", ["Cpkg"]]]));
  });

  it("reports names missing from the index", () => {
    expect(summarizeInstall(index, deps, lookup, [{ name: "Zpkg", deps: true, suggests: false }]).unknown).toEqual(["Zpkg"]);
  });
});

describe("mergeUnmet", () => {
  const summary = (unmet: [string, string[]][]) => ({ total: 0, unknown: [], unresolvable: [], unmet: new Map(unmet) });

  it("joins the missing dependencies of each entry across branches", () => {
    const merged = mergeUnmet([
      summary([["Apkg", ["Bpkg", "Cpkg"]]]),
      summary([
        ["Apkg", ["Cpkg", "Dpkg"]],
        ["Epkg", ["Fpkg"]],
      ]),
    ]);
    expect(merged).toEqual(
      new Map([
        ["Apkg", ["Bpkg", "Cpkg", "Dpkg"]],
        ["Epkg", ["Fpkg"]],
      ]),
    );
  });
});

describe("unmetWarning", () => {
  it("is absent when every dependency is installed", () => {
    expect(unmetWarning([])).toBeNull();
  });

  it("names the missing dependencies", () => {
    expect(unmetWarning(["limma"])).toBe(
      "Builds only if limma is already in the base image; select it or turn Dependencies on.",
    );
    expect(unmetWarning(["limma", "edgeR", "S4Vectors"])).toBe(
      "Builds only if limma, edgeR and S4Vectors are already in the base image; select them or turn Dependencies on.",
    );
  });

  it("lists at most five names", () => {
    expect(unmetWarning(["a1", "a2", "a3", "a4", "a5", "a6", "a7"])).toBe(
      "Builds only if a1, a2, a3, a4, a5 +2 more are already in the base image; select them or turn Dependencies on.",
    );
  });

  it("falls back to a general warning without the dependency index", () => {
    expect(unmetWarning(null)).toMatch(/^Builds only if the packages it depends on/);
  });
});
