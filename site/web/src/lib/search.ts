import type { PackageIndex } from "../../../src/shared/types";

export type Source = "bioconductor" | "cran" | "other";
export type SourceFilter = "all" | "bioconductor" | "cran";

export function sourceOf(repo: string | undefined): Source {
  if (repo === "CRAN") {
    return "cran";
  }
  return repo?.startsWith("BioC") ? "bioconductor" : "other";
}

/** Lowercased names and titles of an index, built once and reused for every query. */
export interface SearchIndex {
  names: readonly string[];
  lowerNames: readonly string[];
  lowerTitles: readonly string[];
  sources: readonly Source[];
}

export function buildSearchIndex(index: PackageIndex): SearchIndex {
  const sources = index.repos.map(sourceOf);
  return {
    names: index.packages.map((row) => row[0]),
    lowerNames: index.packages.map((row) => row[0].toLowerCase()),
    lowerTitles: index.packages.map((row) => row[3].toLowerCase()),
    sources: index.packages.map((row) => sources[row[2]] ?? "other"),
  };
}

export interface SearchOptions {
  source?: SourceFilter;
  limit?: number;
}

export interface SearchResult {
  /** Positions in the index, best match first, at most `limit`. */
  indices: number[];
  /** Number of matches before the limit. */
  total: number;
}

const Tier = { Exact: 0, Prefix: 1, Substring: 2, Title: 3 } as const;
type Tier = (typeof Tier)[keyof typeof Tier];

interface Match {
  index: number;
  tier: Tier;
  /** Secondary key within a tier: name length for prefixes, match position for substrings. */
  weight: number;
}

function compareNames(a: string, b: string): number {
  return a < b ? -1 : a > b ? 1 : 0;
}

/**
 * Ranks packages for a query: exact name, then name prefix (shorter first), then
 * name substring (earlier first), then packages whose name and title contain
 * every word of the query. Ties sort by lowercase name, then by name.
 */
export function search(si: SearchIndex, query: string, options: SearchOptions = {}): SearchResult {
  const { source = "all", limit = 50 } = options;
  const needle = query.trim().toLowerCase();
  if (needle === "") {
    return { indices: [], total: 0 };
  }
  const words = needle.split(/\s+/);
  const matches: Match[] = [];
  for (let i = 0; i < si.lowerNames.length; i++) {
    if (source !== "all" && si.sources[i] !== source) {
      continue;
    }
    const name = si.lowerNames[i] ?? "";
    const position = name.indexOf(needle);
    if (position === 0) {
      matches.push({ index: i, tier: name.length === needle.length ? Tier.Exact : Tier.Prefix, weight: name.length });
    } else if (position > 0) {
      matches.push({ index: i, tier: Tier.Substring, weight: position });
    } else {
      const title = si.lowerTitles[i] ?? "";
      if (words.every((word) => title.includes(word) || name.includes(word))) {
        matches.push({ index: i, tier: Tier.Title, weight: 0 });
      }
    }
  }
  matches.sort(
    (a, b) =>
      a.tier - b.tier ||
      a.weight - b.weight ||
      compareNames(si.lowerNames[a.index] ?? "", si.lowerNames[b.index] ?? "") ||
      compareNames(si.names[a.index] ?? "", si.names[b.index] ?? ""),
  );
  return { indices: matches.slice(0, limit).map((m) => m.index), total: matches.length };
}
