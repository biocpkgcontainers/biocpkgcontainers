import { FLAG_UNRESOLVABLE, type DepsIndex, type PackageIndex, type SpecEntry } from "./types";

/** A spec entry whose package is identified by its position in the index. */
export interface IndexedEntry {
  index: number;
  deps: boolean;
  suggests: boolean;
}

export interface Closure {
  /** Indices of every package the spec installs, ascending. */
  packages: number[];
  /** Indices in `packages` whose index row flags an unresolvable hard dependency. */
  unresolvable: number[];
}

export function nameLookup(index: PackageIndex): Map<string, number> {
  return new Map(index.packages.map((row, i) => [row[0], i]));
}

/** Maps spec entries onto index positions; names absent from the index are returned in `unknown`. */
export function indexEntries(
  lookup: ReadonlyMap<string, number>,
  entries: readonly SpecEntry[],
): { entries: IndexedEntry[]; unknown: string[] } {
  const indexed: IndexedEntry[] = [];
  const unknown: string[] = [];
  for (const { name, deps, suggests } of entries) {
    const index = lookup.get(name);
    if (index === undefined) {
      unknown.push(name);
    } else {
      indexed.push({ index, deps, suggests });
    }
  }
  return { entries: indexed, unknown };
}

function checkNode(graph: DepsIndex, node: number): void {
  if (!Number.isInteger(node) || node < 0 || node >= graph.strong.length) {
    throw new RangeError(`package index ${node} is outside the dependency graph`);
  }
}

/**
 * Packages installed for a spec. Each entry contributes itself; with `deps` its
 * recursive strong dependencies; with `suggests` each suggested package and that
 * package's recursive strong dependencies, but not what the suggested packages suggest.
 */
export function closure(graph: DepsIndex, entries: readonly IndexedEntry[]): number[] {
  if (graph.strong.length !== graph.suggests.length) {
    throw new RangeError("strong and suggests lists differ in length");
  }
  const included = new Set<number>();
  const expanded = new Set<number>();
  const queue: number[] = [];
  const expand = (node: number): void => {
    checkNode(graph, node);
    if (!expanded.has(node)) {
      expanded.add(node);
      queue.push(node);
    }
  };

  for (const { index, deps, suggests } of entries) {
    checkNode(graph, index);
    included.add(index);
    if (deps) {
      expand(index);
    }
    if (suggests) {
      graph.suggests[index]?.forEach(expand);
    }
  }
  // An entry without `deps` is included but not expanded, unless another entry depends on it.
  for (let node = queue.pop(); node !== undefined; node = queue.pop()) {
    included.add(node);
    graph.strong[node]?.forEach(expand);
  }
  return [...included].sort((a, b) => a - b);
}

export function closureOf(index: PackageIndex, graph: DepsIndex, entries: readonly IndexedEntry[]): Closure {
  if (graph.strong.length !== index.packages.length) {
    throw new RangeError("dependency graph is not aligned with the package index");
  }
  const packages = closure(graph, entries);
  const unresolvable = packages.filter((i) => ((index.packages[i]?.[4] ?? 0) & FLAG_UNRESOLVABLE) !== 0);
  return { packages, unresolvable };
}

/**
 * Direct strong dependencies missing from `installed` for each entry without `deps`, keyed by
 * the entry's index. Such an entry builds only when the base image already has them.
 */
export function unmetDependencies(
  graph: DepsIndex,
  entries: readonly IndexedEntry[],
  installed: readonly number[],
): Map<number, number[]> {
  const present = new Set(installed);
  const unmet = new Map<number, number[]>();
  for (const { index, deps } of entries) {
    checkNode(graph, index);
    if (deps) {
      continue;
    }
    const missing = (graph.strong[index] ?? []).filter((dependency) => !present.has(dependency));
    if (missing.length > 0) {
      unmet.set(index, missing);
    }
  }
  return unmet;
}
