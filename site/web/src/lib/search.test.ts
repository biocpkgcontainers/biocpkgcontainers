import { describe, expect, it } from "vitest";
import type { IndexRow, PackageIndex } from "../../../src/shared/types";
import { buildSearchIndex, search, sourceOf } from "./search";

const rows: IndexRow[] = [
  ["DESeq", "1.0", 0, "Differential analysis of count data", 0],
  ["DESeq2", "1.50.0", 0, "Differential gene expression analysis based on the negative binomial distribution", 0],
  ["deseqAnalysis", "0.1", 1, "Wrapper around DESeq2", 0],
  ["edgeR", "4.8.0", 0, "Empirical Analysis of Digital Gene Expression Data in R", 0],
  ["pasilla", "1.38", 2, "Data package with per-exon and per-gene read counts", 0],
  ["tximeta", "1.28", 0, "Transcript quantification import with automatic metadata", 0],
  ["xDESeq", "0.2", 1, "Extensions for DESeq", 0],
];

const index: PackageIndex = {
  schema: 1,
  branch: "release",
  bioc_version: "3.23",
  generated: "2026-10-06T00:00:00Z",
  repos: ["BioCsoft", "CRAN", "BioCexp"],
  packages: rows,
};

const si = buildSearchIndex(index);
const names = (query: string, options = {}) => search(si, query, options).indices.map((i) => rows[i]?.[0]);

describe("search ranking", () => {
  it("puts an exact name first, then prefixes by length, then substrings, then titles", () => {
    expect(names("deseq")).toEqual(["DESeq", "DESeq2", "deseqAnalysis", "xDESeq"]);
  });

  it("is case-insensitive", () => {
    expect(names("EDGER")).toEqual(["edgeR"]);
  });

  it("matches every word of a multi-word query against name and title", () => {
    expect(names("gene expression")).toEqual(["DESeq2", "edgeR"]);
    expect(names("counts per-exon")).toEqual(["pasilla"]);
  });

  it("ranks name matches above title matches", () => {
    expect(names("data")).toEqual(["DESeq", "edgeR", "pasilla", "tximeta"]);
    expect(names("an")).toEqual(["deseqAnalysis", "DESeq", "DESeq2", "edgeR", "pasilla", "tximeta"]);
  });

  it("filters by source", () => {
    expect(names("deseq", { source: "cran" })).toEqual(["deseqAnalysis", "xDESeq"]);
    expect(names("deseq", { source: "bioconductor" })).toEqual(["DESeq", "DESeq2"]);
  });

  it("caps results and reports the total", () => {
    const result = search(si, "deseq", { limit: 2 });
    expect(result.indices).toHaveLength(2);
    expect(result.total).toBe(4);
  });

  it("returns nothing for a blank query", () => {
    expect(search(si, "   ")).toEqual({ indices: [], total: 0 });
  });

  it("classifies repositories", () => {
    expect(sourceOf("BioCann")).toBe("bioconductor");
    expect(sourceOf("CRAN")).toBe("cran");
    expect(sourceOf("Other")).toBe("other");
    expect(sourceOf(undefined)).toBe("other");
  });
});
