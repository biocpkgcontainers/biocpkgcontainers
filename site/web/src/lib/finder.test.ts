import { describe, expect, it } from "vitest";
import type { MetaIndex, PackageIndex } from "../../../src/shared/types";
import { buildCatalogue, finderBranches, imageTargets } from "./finder";
import { search } from "./search";

const meta: MetaIndex = {
  generated: "2026-10-06T00:00:00Z",
  branches: {
    release: { bioc_version: "3.23", bioc2u: true },
    devel: { bioc_version: "3.24", bioc2u: false },
  },
};

const release: PackageIndex = {
  schema: 1,
  branch: "release",
  bioc_version: "3.23",
  generated: "",
  repos: ["BioCsoft", "CRAN", "BioCexp"],
  packages: [
    ["DESeq2", "1.50.0", 0, "Differential gene expression analysis", 0],
    ["OldTool", "2.0.0", 0, "Removed from devel", 2],
    ["ggplot2", "4.0.0", 1, "Grammar of graphics", 0],
    ["pasilla", "1.38", 2, "Read counts", 0],
  ],
};

const devel: PackageIndex = {
  schema: 1,
  branch: "devel",
  bioc_version: "3.24",
  generated: "",
  repos: ["CRAN", "BioCsoft"],
  packages: [
    ["ggplot2", "4.0.1", 0, "Grammar of graphics", 0],
    ["DESeq2", "1.51.2", 1, "Differential gene expression analysis", 0],
    ["NewTool", "0.99.1", 1, "Accepted in devel", 0],
  ],
};

const catalogue = buildCatalogue([devel, release]);
const find = (name: string) => {
  const pkg = catalogue.packages.find((p) => p.name === name);
  if (!pkg) {
    throw new Error(`${name} is not in the catalogue`);
  }
  return pkg;
};

describe("finderBranches", () => {
  it("lists every published branch in display order", () => {
    expect(finderBranches(meta)).toEqual(["release", "devel"]);
    expect(finderBranches({ ...meta, branches: { devel: meta.branches.devel } } as MetaIndex)).toEqual(["devel"]);
  });

  it("falls back to release without a branch list", () => {
    expect(finderBranches(null)).toEqual(["release"]);
    expect(finderBranches({ ...meta, branches: {} } as MetaIndex)).toEqual(["release"]);
  });
});

describe("buildCatalogue", () => {
  it("lists each package once and describes it from the first branch in display order", () => {
    expect(catalogue.packages.map((p) => p.name)).toEqual(["DESeq2", "OldTool", "ggplot2", "pasilla", "NewTool"]);
    expect(find("DESeq2").primary).toEqual({
      version: "1.50.0",
      repo: "BioCsoft",
      title: "Differential gene expression analysis",
      flags: 0,
    });
    expect(find("NewTool").primary.version).toBe("0.99.1");
    expect(catalogue.versions).toEqual({ release: "3.23", devel: "3.24" });
  });

  it("finds packages that only one branch lists", () => {
    const names = (query: string) => search(catalogue.search, query).indices.map((i) => catalogue.packages[i]?.name);
    expect(names("newtool")).toEqual(["NewTool"]);
    expect(names("oldtool")).toEqual(["OldTool"]);
    expect(names("graphics")).toEqual(["ggplot2"]);
  });
});

describe("imageTargets", () => {
  it("offers every target of a software package listed in both branches", () => {
    expect(imageTargets(find("DESeq2"), meta)).toEqual([
      { branch: "release", variant: "bioconductor" },
      { branch: "release", variant: "bioc2u" },
      { branch: "devel", variant: "bioconductor" },
    ]);
  });

  it("offers only the branches whose index lists the package as software", () => {
    expect(imageTargets(find("NewTool"), meta)).toEqual([{ branch: "devel", variant: "bioconductor" }]);
    expect(imageTargets(find("OldTool"), meta)).toEqual([
      { branch: "release", variant: "bioconductor" },
      { branch: "release", variant: "bioc2u" },
    ]);
  });

  it("offers nothing for packages outside the software repository", () => {
    expect(imageTargets(find("ggplot2"), meta)).toEqual([]);
    expect(imageTargets(find("pasilla"), meta)).toEqual([]);
  });

  it("skips bases that are not published", () => {
    const noBioc2u: MetaIndex = {
      ...meta,
      branches: { ...meta.branches, release: { bioc_version: "3.23", bioc2u: false } },
    };
    expect(imageTargets(find("OldTool"), noBioc2u)).toEqual([{ branch: "release", variant: "bioconductor" }]);
    expect(imageTargets(find("OldTool"), null)).toEqual([{ branch: "release", variant: "bioconductor" }]);
  });
});
