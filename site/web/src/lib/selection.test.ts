import { describe, expect, it } from "vitest";
import type { MetaIndex } from "../../../src/shared/types";
import {
  addPackage,
  DEFAULT_SELECTION,
  loadSelection,
  parseSelection,
  planTargets,
  saveSelection,
  STORAGE_KEY,
  toggleValue,
} from "./selection";

const meta: MetaIndex = {
  generated: "2026-10-06T00:00:00Z",
  branches: {
    release: { bioc_version: "3.23", bioc2u: true },
    devel: { bioc_version: "3.24", bioc2u: false },
  },
};

describe("stored selection", () => {
  it("keeps valid entries and drops malformed ones", () => {
    const parsed = parseSelection({
      packages: [
        { name: "DESeq2", deps: true, suggests: true },
        { name: "DESeq2", deps: false, suggests: false },
        { name: "bad name" },
        { name: "limma", deps: false },
        "edgeR",
      ],
      branches: ["devel", "nightly"],
      variants: [],
      alias: "rnaseq",
    });
    expect(parsed).toEqual({
      packages: [
        { name: "DESeq2", deps: true, suggests: true },
        { name: "limma", deps: false, suggests: false },
      ],
      branches: ["devel"],
      variants: ["bioconductor"],
      alias: "rnaseq",
    });
  });

  it("falls back to the default for anything unreadable", () => {
    expect(parseSelection(null)).toEqual(DEFAULT_SELECTION);
    expect(loadSelection({ getItem: () => "{not json" })).toEqual(DEFAULT_SELECTION);
    expect(
      loadSelection({
        getItem: () => {
          throw new Error("blocked");
        },
      }),
    ).toEqual(DEFAULT_SELECTION);
    expect(loadSelection(null)).toEqual(DEFAULT_SELECTION);
  });

  it("round-trips through storage and survives a failing write", () => {
    const store = new Map<string, string>();
    const selection = addPackage(DEFAULT_SELECTION, "limma", 100);
    saveSelection(selection, { setItem: (k, v) => store.set(k, v) });
    expect(loadSelection({ getItem: (k) => store.get(k) ?? null })).toEqual(selection);
    expect(store.has(STORAGE_KEY)).toBe(true);
    expect(() =>
      saveSelection(selection, {
        setItem: () => {
          throw new Error("quota");
        },
      }),
    ).not.toThrow();
  });
});

describe("selection updates", () => {
  it("adds packages with Dependencies on and Suggests off, up to the limit", () => {
    const one = addPackage(DEFAULT_SELECTION, "limma", 2);
    expect(one.packages).toEqual([{ name: "limma", deps: true, suggests: false }]);
    expect(addPackage(one, "limma", 2)).toBe(one);
    const two = addPackage(one, "edgeR", 2);
    expect(addPackage(two, "DESeq2", 2)).toBe(two);
  });

  it("keeps values in display order", () => {
    expect(toggleValue(["devel"], "release", true, ["release", "devel"])).toEqual(["release", "devel"]);
    expect(toggleValue(["release", "devel"], "release", false, ["release", "devel"])).toEqual(["devel"]);
  });
});

describe("planTargets", () => {
  it("pairs branches and bases, skipping bases with no image for the branch", () => {
    expect(planTargets(["release", "devel"], ["bioconductor", "bioc2u"], meta)).toEqual({
      targets: [
        { branch: "devel", variant: "bioconductor" },
        { branch: "release", variant: "bioc2u" },
        { branch: "release", variant: "bioconductor" },
      ],
      unavailable: [{ branch: "devel", variant: "bioc2u" }],
    });
  });

  it("treats branches missing from the metadata as unavailable", () => {
    const releaseOnly = { ...meta, branches: { release: meta.branches.release } } as MetaIndex;
    expect(planTargets(["devel"], ["bioconductor"], releaseOnly)).toEqual({
      targets: [],
      unavailable: [{ branch: "devel", variant: "bioconductor" }],
    });
  });
});
