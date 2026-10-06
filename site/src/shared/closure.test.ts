import { describe, expect, it } from "vitest";
import { closure, closureOf, indexEntries, nameLookup, unmetDependencies, type IndexedEntry } from "./closure";
import { FLAG_DEPRECATED, FLAG_UNRESOLVABLE, type DepsIndex, type IndexRow, type PackageIndex } from "./types";

// A -> B -> C (strong), A suggests D and F, D -> E (strong), D suggests G, G -> A (strong).
const NAMES = ["A", "B", "C", "D", "E", "F", "G"] as const;
const GRAPH: DepsIndex = {
  schema: 1,
  strong: [[1], [2], [], [4], [], [], [0]],
  suggests: [[3, 5], [], [], [6], [], [], []],
};
const at = (name: (typeof NAMES)[number]) => NAMES.indexOf(name);
const names = (indices: number[]) => indices.map((i) => NAMES[i]);
const pick = (name: (typeof NAMES)[number], deps: boolean, suggests: boolean): IndexedEntry => ({
  index: at(name),
  deps,
  suggests,
});

function packageIndex(flags: Record<string, number> = {}): PackageIndex {
  return {
    schema: 1,
    branch: "release",
    bioc_version: "3.23",
    generated: "2026-10-06T00:00:00Z",
    repos: ["BioCsoft", "CRAN"],
    packages: NAMES.map((name): IndexRow => [name, "1.0.0", 0, `Package ${name}`, flags[name] ?? 0]),
  };
}

describe("closure", () => {
  it("is the package alone without flags", () => {
    expect(names(closure(GRAPH, [pick("A", false, false)]))).toEqual(["A"]);
  });

  it("adds recursive strong dependencies with deps", () => {
    expect(names(closure(GRAPH, [pick("A", true, false)]))).toEqual(["A", "B", "C"]);
  });

  it("adds Suggests and their strong dependencies, but not their Suggests", () => {
    expect(names(closure(GRAPH, [pick("A", false, true)]))).toEqual(["A", "D", "E", "F"]);
    expect(names(closure(GRAPH, [pick("A", true, true)]))).toEqual(["A", "B", "C", "D", "E", "F"]);
  });

  it("expands an entry without deps when another entry depends on it", () => {
    const expected = ["A", "B", "C", "G"];
    expect(names(closure(GRAPH, [pick("A", false, false), pick("G", true, false)]))).toEqual(expected);
    expect(names(closure(GRAPH, [pick("G", true, false), pick("A", false, false)]))).toEqual(expected);
  });

  it("follows the strong dependencies of a Suggests but not its Suggests", () => {
    expect(names(closure(GRAPH, [pick("D", false, true)]))).toEqual(["A", "B", "C", "D", "G"]);
  });

  it("terminates on dependency cycles", () => {
    const cyclic: DepsIndex = { schema: 1, strong: [[1], [0]], suggests: [[], []] };
    expect(closure(cyclic, [{ index: 0, deps: true, suggests: false }])).toEqual([0, 1]);
  });

  it("is empty for no entries", () => {
    expect(closure(GRAPH, [])).toEqual([]);
  });

  it("rejects indices outside the graph", () => {
    expect(() => closure(GRAPH, [{ index: 7, deps: false, suggests: false }])).toThrow(RangeError);
    expect(() => closure(GRAPH, [{ index: -1, deps: true, suggests: false }])).toThrow(RangeError);
    expect(() => closure(GRAPH, [{ index: 0.5, deps: true, suggests: false }])).toThrow(RangeError);
    const dangling: DepsIndex = { schema: 1, strong: [[3]], suggests: [[]] };
    expect(() => closure(dangling, [{ index: 0, deps: true, suggests: false }])).toThrow(RangeError);
  });

  it("matches the per-entry union of strong closures on random graphs", () => {
    let seed = 20261006;
    const random = () => {
      seed = (seed * 1103515245 + 12345) % 2 ** 31;
      return seed / 2 ** 31;
    };
    for (let round = 0; round < 200; round++) {
      const size = 2 + Math.floor(random() * 30);
      const edges = () =>
        Array.from({ length: size }, () =>
          Array.from({ length: Math.floor(random() * 4) }, () => Math.floor(random() * size)),
        );
      const graph: DepsIndex = { schema: 1, strong: edges(), suggests: edges() };
      const entries = Array.from({ length: 1 + Math.floor(random() * 5) }, () => ({
        index: Math.floor(random() * size),
        deps: random() < 0.6,
        suggests: random() < 0.4,
      }));
      expect(closure(graph, entries)).toEqual(referenceClosure(graph, entries));
    }
  });
});

describe("closureOf", () => {
  it("reports packages flagged with an unresolvable dependency", () => {
    const index = packageIndex({ B: FLAG_UNRESOLVABLE, C: FLAG_DEPRECATED, E: FLAG_UNRESOLVABLE | FLAG_DEPRECATED });
    const result = closureOf(index, GRAPH, [pick("A", true, false)]);
    expect(names(result.packages)).toEqual(["A", "B", "C"]);
    expect(names(result.unresolvable)).toEqual(["B"]);
  });

  it("rejects a graph that is not aligned with the index", () => {
    const short: DepsIndex = { schema: 1, strong: [[]], suggests: [[]] };
    expect(() => closureOf(packageIndex(), short, [])).toThrow(RangeError);
  });
});

describe("unmetDependencies", () => {
  const unmet = (entries: IndexedEntry[]) => {
    const result = unmetDependencies(GRAPH, entries, closure(GRAPH, entries));
    return Object.fromEntries([...result].map(([entry, missing]) => [NAMES[entry], names(missing)]));
  };

  it("lists the direct strong dependencies of an entry without deps", () => {
    expect(unmet([pick("A", false, false)])).toEqual({ A: ["B"] });
    expect(unmet([pick("G", false, false)])).toEqual({ G: ["A"] });
  });

  it("ignores entries with deps and entries without strong dependencies", () => {
    expect(unmet([pick("A", true, false), pick("C", false, false), pick("F", false, false)])).toEqual({});
  });

  it("counts dependencies another entry installs", () => {
    expect(unmet([pick("A", false, false), pick("B", false, false)])).toEqual({ B: ["C"] });
    expect(unmet([pick("A", false, false), pick("G", true, false)])).toEqual({});
  });

  it("counts dependencies installed through the entry's own Suggests", () => {
    expect(unmet([pick("D", false, true)])).toEqual({ D: ["E"] });
    // 0 -> 1 (strong), 0 suggests 2, 2 -> 1 (strong).
    const graph: DepsIndex = { schema: 1, strong: [[1], [], [1]], suggests: [[2], [], []] };
    const entries = [{ index: 0, deps: false, suggests: true }];
    expect(unmetDependencies(graph, entries, closure(graph, entries)).size).toBe(0);
  });

  it("rejects indices outside the graph", () => {
    expect(() => unmetDependencies(GRAPH, [{ index: 7, deps: false, suggests: false }], [])).toThrow(RangeError);
  });
});

describe("indexEntries", () => {
  it("maps names to index positions and reports unknown names", () => {
    const lookup = nameLookup(packageIndex());
    const result = indexEntries(lookup, [
      { name: "D", deps: true, suggests: false },
      { name: "Missing", deps: true, suggests: true },
      { name: "a", deps: false, suggests: true },
    ]);
    expect(result.entries).toEqual([{ index: 3, deps: true, suggests: false }]);
    expect(result.unknown).toEqual(["Missing", "a"]);
  });
});

/** Union over entries of the entry, its strong closure (deps) and each Suggests with its strong closure (suggests). */
function referenceClosure(graph: DepsIndex, entries: readonly IndexedEntry[]): number[] {
  const strongClosure = (start: number): Set<number> => {
    const seen = new Set<number>();
    const stack = [...(graph.strong[start] ?? [])];
    for (let node = stack.pop(); node !== undefined; node = stack.pop()) {
      if (!seen.has(node)) {
        seen.add(node);
        stack.push(...(graph.strong[node] ?? []));
      }
    }
    return seen;
  };
  const all = new Set<number>();
  for (const { index, deps, suggests } of entries) {
    all.add(index);
    if (deps) {
      strongClosure(index).forEach((n) => all.add(n));
    }
    if (suggests) {
      for (const s of graph.suggests[index] ?? []) {
        all.add(s);
        strongClosure(s).forEach((n) => all.add(n));
      }
    }
  }
  return [...all].sort((a, b) => a - b);
}
