import { describe, expect, it } from "vitest";
import { andList, orList } from "./format";

describe("orList", () => {
  it("joins items with commas and a final or", () => {
    expect(orList([])).toBe("");
    expect(orList(["CRAN"])).toBe("CRAN");
    expect(orList(["Bioconductor 3.23", "CRAN"])).toBe("Bioconductor 3.23 or CRAN");
    expect(orList(["Bioconductor 3.23", "Bioconductor 3.24", "CRAN"])).toBe("Bioconductor 3.23, Bioconductor 3.24 or CRAN");
  });
});

describe("andList", () => {
  it("joins items with commas and a final and", () => {
    expect(andList([])).toBe("");
    expect(andList(["limma"])).toBe("limma");
    expect(andList(["limma", "edgeR"])).toBe("limma and edgeR");
    expect(andList(["limma", "edgeR", "S4Vectors"])).toBe("limma, edgeR and S4Vectors");
  });
});
