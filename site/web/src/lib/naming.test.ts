import { describe, expect, it } from "vitest";
import { biocBranch, groupRefs, imageRefs, pullCommand, refsOf, repositoryName, splitRef, tagsFor } from "./naming";
import { DEFAULT_NAMING } from "./project";

describe("tags", () => {
  it("follows the Bioconductor branch", () => {
    expect(biocBranch("release", "3.23")).toBe("RELEASE_3_23");
    expect(biocBranch("devel", "3.24")).toBe("devel");
    expect(biocBranch("release", null)).toBeNull();
    expect(biocBranch("release", "3.x")).toBeNull();
  });

  it("lists the tags pushed for each branch", () => {
    expect(tagsFor("release", "3.23")).toEqual(["RELEASE_3_23", "release"]);
    expect(tagsFor("devel", "3.24")).toEqual(["devel"]);
  });

  it("leaves out tags that need an unknown version", () => {
    expect(tagsFor("release", null)).toEqual(["release"]);
    expect(tagsFor("release", null, { release: ["{version}-x", "stable"], devel: [] })).toEqual(["stable"]);
  });
});

describe("image references", () => {
  it("lowercases the id into the repository template", () => {
    expect(repositoryName(DEFAULT_NAMING, "package", "bioconductor", "DESeq2")).toBe("biocpkg-deseq2");
    expect(repositoryName(DEFAULT_NAMING, "package", "bioc2u", "SummarizedExperiment")).toBe(
      "biocpkg-bioc2u-summarizedexperiment",
    );
    expect(repositoryName(DEFAULT_NAMING, "combo", "bioc2u", "0123456789abcdef")).toBe("biocpkg-combo-bioc2u-0123456789abcdef");
  });

  it("builds every reference of a target", () => {
    expect(imageRefs(DEFAULT_NAMING, "package", "bioconductor", "DESeq2", "release", "3.23")).toEqual([
      "ghcr.io/biocpkgcontainers/biocpkg-deseq2:RELEASE_3_23",
      "ghcr.io/biocpkgcontainers/biocpkg-deseq2:release",
    ]);
    expect(imageRefs(DEFAULT_NAMING, "combo", "bioconductor", "rnaseq-tools", "devel", "3.24")).toEqual([
      "ghcr.io/biocpkgcontainers/biocpkg-combo-rnaseq-tools:devel",
    ]);
  });

  it("picks the references of one id from a combination's references", () => {
    const refs = [
      "ghcr.io/other/biocpkg-combo-0123456789abcdef:devel",
      "ghcr.io/other/biocpkg-combo-rnaseq-tools:devel",
      "ghcr.io/other/biocpkg-combo-xrnaseq-tools:devel",
    ];
    expect(refsOf(DEFAULT_NAMING, "combo", "bioconductor", "rnaseq-tools", refs)).toEqual([
      "ghcr.io/other/biocpkg-combo-rnaseq-tools:devel",
    ]);
    expect(refsOf(DEFAULT_NAMING, "combo", "bioc2u", "rnaseq-tools", refs)).toEqual([]);
  });

  it("splits a reference into registry, repository and tag", () => {
    expect(splitRef("ghcr.io/biocpkgcontainers/biocpkg-deseq2:RELEASE_3_23")).toEqual({
      registry: "ghcr.io/biocpkgcontainers",
      repository: "biocpkg-deseq2",
      tag: "RELEASE_3_23",
    });
    expect(splitRef("ghcr.io/biocpkgcontainers/biocpkg-deseq2")).toBeNull();
  });
});

describe("pull commands", () => {
  it("prefixes a plain reference with docker pull", () => {
    expect(pullCommand("ghcr.io/biocpkgcontainers/biocpkg-combo-0123456789abcdef:release")).toBe(
      "docker pull ghcr.io/biocpkgcontainers/biocpkg-combo-0123456789abcdef:release",
    );
    expect(pullCommand("localhost:5000/team/biocpkg-limma:devel")).toBe("docker pull localhost:5000/team/biocpkg-limma:devel");
  });

  it.each([
    "ghcr.io/o/biocpkg-deseq2:release; rm -rf ~",
    "ghcr.io/o/biocpkg-deseq2:release && curl x",
    "ghcr.io/o/BIOCPKG:release",
    "ghcr.io/o/biocpkg-deseq2",
    "ghcr.io/o/biocpkg-deseq2:$(id)",
    "ghcr.io/o/biocpkg-deseq2:release\n",
    "",
  ])("refuses %j", (ref) => {
    expect(pullCommand(ref)).toBeNull();
  });
});

describe("reference groups", () => {
  const REGISTRY = "ghcr.io/biocpkgcontainers";
  const refs = (repository: string, tags: string[]) => tags.map((tag) => `${REGISTRY}/${repository}:${tag}`);

  it("keeps the references of one repository in one group", () => {
    const own = refs("biocpkg-combo-0123456789abcdef", ["RELEASE_3_23", "release"]);
    expect(groupRefs(own)).toEqual([{ name: "biocpkg-combo-0123456789abcdef", refs: own }]);
  });

  it("names each repository by its id or alias", () => {
    const own = refs("biocpkg-combo-bioc2u-0123456789abcdef", ["RELEASE_3_23", "release"]);
    const alias = refs("biocpkg-combo-bioc2u-0123-tools", ["RELEASE_3_23", "release"]);
    expect(groupRefs([...own, ...alias])).toEqual([
      { name: "0123456789abcdef", refs: own },
      { name: "0123-tools", refs: alias },
    ]);
  });

  it("falls back to the full repository when names would repeat", () => {
    const a = "ghcr.io/a/biocpkg-combo-x:devel";
    const b = "ghcr.io/b/biocpkg-combo-x:devel";
    expect(groupRefs([a, b]).map((group) => group.name)).toEqual(["ghcr.io/a/biocpkg-combo-x", "ghcr.io/b/biocpkg-combo-x"]);
  });

  it("is empty without references", () => {
    expect(groupRefs([])).toEqual([]);
  });
});
