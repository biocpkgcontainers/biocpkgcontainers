import type { Branch, MetaIndex, PackageIndex, Target } from "../../../src/shared/types";
import { BRANCH_ORDER, displayOrder } from "./labels";
import { PACKAGE_REPOS, PACKAGE_TARGETS } from "./project";
import { sourceOf, type SearchIndex } from "./search";

/** A package as one branch index lists it. */
export interface Listing {
  version: string;
  repo: string | undefined;
  title: string;
  flags: number;
}

export interface FinderPackage {
  name: string;
  /** The listing of the first branch, in display order, that has the package. */
  primary: Listing;
  branches: Partial<Record<Branch, Listing>>;
}

/** Packages of several branch indexes merged by name; positions in `search` are positions in `packages`. */
export interface Catalogue {
  packages: FinderPackage[];
  search: SearchIndex;
  /** Bioconductor version of each merged index, in display order. */
  versions: Partial<Record<Branch, string>>;
}

/** Branch indexes to search: every published branch, or release while the branch list is unknown. */
export function finderBranches(meta: MetaIndex | null): Branch[] {
  const published = meta ? BRANCH_ORDER.filter((branch) => meta.branches[branch] !== undefined) : [];
  return published.length > 0 ? published : ["release"];
}

export function buildCatalogue(indexes: readonly PackageIndex[]): Catalogue {
  const ordered = [...indexes].sort((a, b) => BRANCH_ORDER.indexOf(a.branch) - BRANCH_ORDER.indexOf(b.branch));
  const byName = new Map<string, FinderPackage>();
  const packages: FinderPackage[] = [];
  const versions: Partial<Record<Branch, string>> = {};
  for (const index of ordered) {
    versions[index.branch] = index.bioc_version;
    for (const [name, version, repoIdx, title, flags] of index.packages) {
      const listing: Listing = { version, repo: index.repos[repoIdx], title, flags };
      const known = byName.get(name);
      if (known) {
        known.branches[index.branch] = listing;
      } else {
        const created: FinderPackage = { name, primary: listing, branches: { [index.branch]: listing } };
        byName.set(name, created);
        packages.push(created);
      }
    }
  }
  return {
    packages,
    search: {
      names: packages.map((p) => p.name),
      lowerNames: packages.map((p) => p.name.toLowerCase()),
      lowerTitles: packages.map((p) => p.primary.title.toLowerCase()),
      sources: packages.map((p) => sourceOf(p.primary.repo)),
    },
    versions,
  };
}

/**
 * Per-package image targets of a package, in display order: those whose branch index
 * lists it from a repository that gets images and whose base is published. Without
 * the branch list only the Bioconductor base is assumed.
 */
export function imageTargets(pkg: FinderPackage, meta: MetaIndex | null): Target[] {
  return displayOrder(PACKAGE_TARGETS).filter((target) => {
    const repo = pkg.branches[target.branch]?.repo;
    if (repo === undefined || !PACKAGE_REPOS.has(repo)) {
      return false;
    }
    if (meta === null) {
      return target.variant === "bioconductor";
    }
    const info = meta.branches[target.branch];
    return info !== undefined && (target.variant !== "bioc2u" || info.bioc2u);
  });
}
