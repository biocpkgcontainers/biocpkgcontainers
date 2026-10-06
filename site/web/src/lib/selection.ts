import { BRANCHES, isValidPackageName, normalizeTargets, VARIANTS } from "../../../src/shared/spec";
import type { Branch, MetaIndex, SpecEntry, Target, Variant } from "../../../src/shared/types";

/** What a visitor has chosen on the request page. */
export interface Selection {
  /** In the order they were added. */
  packages: SpecEntry[];
  branches: Branch[];
  variants: Variant[];
  alias: string;
}

export const DEFAULT_SELECTION: Selection = {
  packages: [],
  branches: ["release"],
  variants: ["bioconductor"],
  alias: "",
};

export const STORAGE_KEY = "biocpkgcontainers.request.v1";
const MAX_STORED_PACKAGES = 100;
const MAX_ALIAS_LENGTH = 64;

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function pick<T extends string>(raw: unknown, allowed: readonly T[]): T[] {
  return Array.isArray(raw) ? allowed.filter((value) => raw.includes(value)) : [];
}

/** Reads a stored selection, dropping anything malformed. */
export function parseSelection(raw: unknown): Selection {
  if (!isRecord(raw)) {
    return DEFAULT_SELECTION;
  }
  const packages: SpecEntry[] = [];
  const seen = new Set<string>();
  for (const item of Array.isArray(raw.packages) ? raw.packages : []) {
    if (!isRecord(item) || !isValidPackageName(item.name) || seen.has(item.name)) {
      continue;
    }
    seen.add(item.name);
    packages.push({ name: item.name, deps: item.deps !== false, suggests: item.suggests === true });
    if (packages.length === MAX_STORED_PACKAGES) {
      break;
    }
  }
  const branches = pick(raw.branches, BRANCHES);
  const variants = pick(raw.variants, VARIANTS);
  const alias = typeof raw.alias === "string" && raw.alias.length <= MAX_ALIAS_LENGTH ? raw.alias : "";
  return {
    packages,
    branches: branches.length > 0 ? branches : DEFAULT_SELECTION.branches,
    variants: variants.length > 0 ? variants : DEFAULT_SELECTION.variants,
    alias,
  };
}

type ReadableStorage = Pick<Storage, "getItem">;
type WritableStorage = Pick<Storage, "setItem">;

function browserStorage(): Storage | null {
  try {
    return globalThis.localStorage ?? null;
  } catch {
    return null;
  }
}

export function loadSelection(storage: ReadableStorage | null = browserStorage()): Selection {
  try {
    const text = storage?.getItem(STORAGE_KEY);
    return text ? parseSelection(JSON.parse(text)) : DEFAULT_SELECTION;
  } catch {
    return DEFAULT_SELECTION;
  }
}

export function saveSelection(selection: Selection, storage: WritableStorage | null = browserStorage()): void {
  try {
    storage?.setItem(STORAGE_KEY, JSON.stringify(selection));
  } catch {
    // Storage can be full or disabled; the selection then lasts for this page view.
  }
}

export function hasPackage(selection: Selection, name: string): boolean {
  return selection.packages.some((entry) => entry.name === name);
}

export function addPackage(selection: Selection, name: string, max: number): Selection {
  if (hasPackage(selection, name) || selection.packages.length >= max || !isValidPackageName(name)) {
    return selection;
  }
  return { ...selection, packages: [...selection.packages, { name, deps: true, suggests: false }] };
}

export function removePackage(selection: Selection, name: string): Selection {
  return { ...selection, packages: selection.packages.filter((entry) => entry.name !== name) };
}

export function togglePackage(selection: Selection, name: string, max: number): Selection {
  return hasPackage(selection, name) ? removePackage(selection, name) : addPackage(selection, name, max);
}

export function setFlag(selection: Selection, name: string, flag: "deps" | "suggests", value: boolean): Selection {
  return {
    ...selection,
    packages: selection.packages.map((entry) => (entry.name === name ? { ...entry, [flag]: value } : entry)),
  };
}

export function toggleValue<T extends string>(values: readonly T[], value: T, on: boolean, order: readonly T[]): T[] {
  return order.filter((item) => (item === value ? on : values.includes(item)));
}

export interface TargetPlan {
  /** Targets to request, sorted by branch then base. */
  targets: Target[];
  /** Chosen combinations with no base image for that branch. */
  unavailable: Target[];
}

/** Every chosen branch and base pair whose branch is published and whose base exists. */
export function planTargets(branches: readonly Branch[], variants: readonly Variant[], meta: MetaIndex | null): TargetPlan {
  const targets: Target[] = [];
  const unavailable: Target[] = [];
  for (const branch of branches) {
    const info = meta?.branches[branch];
    for (const variant of variants) {
      const ok = info !== undefined && (variant !== "bioc2u" || info.bioc2u);
      (ok ? targets : unavailable).push({ branch, variant });
    }
  }
  return {
    targets: targets.length > 0 ? normalizeTargets(targets) : [],
    unavailable,
  };
}
