import { closureOf, indexEntries, unmetDependencies } from "../../../src/shared/closure";
import type { DepsIndex, PackageIndex, SpecEntry } from "../../../src/shared/types";
import { andList } from "./format";

export interface InstallSummary {
  /** Packages the image installs for the spec, base packages excluded. */
  total: number;
  /** Selected names missing from this branch's index. */
  unknown: string[];
  /** Installed packages flagged as having a dependency that cannot be installed. */
  unresolvable: string[];
  /** For each entry without dependencies, its direct dependencies that the spec does not install. */
  unmet: Map<string, string[]>;
}

export function summarizeInstall(
  index: PackageIndex,
  deps: DepsIndex,
  lookup: ReadonlyMap<string, number>,
  entries: readonly SpecEntry[],
): InstallSummary {
  const nameOf = (i: number) => index.packages[i]?.[0] ?? String(i);
  const mapped = indexEntries(lookup, entries);
  const result = closureOf(index, deps, mapped.entries);
  const unmet = unmetDependencies(deps, mapped.entries, result.packages);
  return {
    total: result.packages.length,
    unknown: mapped.unknown,
    unresolvable: result.unresolvable.map(nameOf),
    unmet: new Map([...unmet].map(([entry, missing]) => [nameOf(entry), missing.map(nameOf)])),
  };
}

/** Unmet dependencies of each entry on any of the branches. */
export function mergeUnmet(summaries: readonly InstallSummary[]): Map<string, string[]> {
  const merged = new Map<string, string[]>();
  for (const summary of summaries) {
    for (const [name, missing] of summary.unmet) {
      merged.set(name, [...new Set([...(merged.get(name) ?? []), ...missing])]);
    }
  }
  return merged;
}

const LISTED = 5;

/** Warning for an entry without dependencies; `missing` is null when the dependency index is not loaded. */
export function unmetWarning(missing: readonly string[] | null): string | null {
  if (missing === null) {
    return "Builds only if the packages it depends on are already in the base image or installed by another entry.";
  }
  if (missing.length === 0) {
    return null;
  }
  const rest = missing.length - LISTED;
  const names = rest > 0 ? `${missing.slice(0, LISTED).join(", ")} +${rest} more` : andList(missing);
  const one = missing.length === 1;
  return `Builds only if ${names} ${one ? "is" : "are"} already in the base image; select ${one ? "it" : "them"} or turn Dependencies on.`;
}
