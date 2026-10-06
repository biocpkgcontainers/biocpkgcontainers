import type { Branch, ComboFile, Spec, SpecEntry, Target, Variant } from "./types";

export const SCHEMA = 1;
export const NAME_RE = /^[A-Za-z][A-Za-z0-9.]*[A-Za-z0-9]$/;
export const ALIAS_RE = /^[a-z0-9][a-z0-9-]{1,38}[a-z0-9]$/;
export const ID_RE = /^[0-9a-f]{16}$/;
export const RESERVED_ALIASES: ReadonlySet<string> = new Set([
  "release",
  "devel",
  "latest",
  "combo",
  "biocpkg",
  "bioc2u",
]);
export const BRANCHES: readonly Branch[] = ["devel", "release"];
export const VARIANTS: readonly Variant[] = ["bioc2u", "bioconductor"];
export const MAX_PACKAGES = 100;
export const MAX_TARGETS = 4;

export class SpecError extends Error {
  override name = "SpecError";
}

type JsonObject = Record<string, unknown>;

function isObject(value: unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** Ordinal string order, matching Python's `sorted` on str. */
export function compareCodePoints(a: string, b: string): number {
  return a < b ? -1 : a > b ? 1 : 0;
}

export function isValidPackageName(name: unknown): name is string {
  return typeof name === "string" && name.length >= 2 && name.length <= 64 && NAME_RE.test(name);
}

export function isComboId(value: unknown): value is string {
  return typeof value === "string" && ID_RE.test(value);
}

function entry(raw: unknown, index: number): SpecEntry {
  if (!isObject(raw)) {
    throw new SpecError(`packages[${index}] must be an object`);
  }
  const extra = Object.keys(raw)
    .filter((key) => key !== "name" && key !== "deps" && key !== "suggests")
    .sort(compareCodePoints);
  if (extra.length > 0) {
    throw new SpecError(`packages[${index}] has unknown keys: ${JSON.stringify(extra)}`);
  }
  const { name, deps, suggests } = raw;
  if (!isValidPackageName(name)) {
    throw new SpecError(`packages[${index}].name is not a valid R package name: ${JSON.stringify(name)}`);
  }
  if (typeof deps !== "boolean") {
    throw new SpecError(`packages[${index}].deps must be true or false`);
  }
  if (typeof suggests !== "boolean") {
    throw new SpecError(`packages[${index}].suggests must be true or false`);
  }
  return { name, deps, suggests };
}

/** Validates a spec and returns it with packages sorted by name. */
export function normalize(raw: unknown): Spec {
  if (!isObject(raw)) {
    throw new SpecError("spec must be an object");
  }
  if (raw.schema !== SCHEMA) {
    throw new SpecError(`schema must be ${SCHEMA}`);
  }
  const packages = raw.packages;
  if (!Array.isArray(packages) || packages.length < 1 || packages.length > MAX_PACKAGES) {
    throw new SpecError(`packages must list 1 to ${MAX_PACKAGES} entries`);
  }
  const entries = packages.map((p: unknown, i) => entry(p, i));
  const seen = new Set<string>();
  const duplicates = new Set<string>();
  for (const { name } of entries) {
    (seen.has(name) ? duplicates : seen).add(name);
  }
  if (duplicates.size > 0) {
    throw new SpecError(`duplicate packages: ${JSON.stringify([...duplicates].sort(compareCodePoints))}`);
  }
  entries.sort((a, b) => compareCodePoints(a.name, b.name));
  return { schema: SCHEMA, packages: entries };
}

/** Canonical JSON text of a spec; the input is validated first. */
export function canonical(raw: unknown): string {
  const spec = normalize(raw);
  // Keys are inserted in sorted order; names are ASCII, so no escaping differs from Python.
  return JSON.stringify({
    packages: spec.packages.map(({ deps, name, suggests }) => ({ deps, name, suggests })),
    schema: spec.schema,
  });
}

export async function sha256Hex(text: string): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, "0")).join("");
}

export async function comboId(raw: unknown): Promise<string> {
  return (await sha256Hex(canonical(raw))).slice(0, 16);
}

/** Spec of a per-package image: the package with dependencies and Suggests. */
export function packageSpec(name: string): Spec {
  return normalize({ schema: SCHEMA, packages: [{ name, deps: true, suggests: true }] });
}

function compareTargets(a: Target, b: Target): number {
  return compareCodePoints(a.branch, b.branch) || compareCodePoints(a.variant, b.variant);
}

/** Validates targets and returns them unique and sorted by (branch, variant). */
export function normalizeTargets(raw: unknown): Target[] {
  if (!Array.isArray(raw) || raw.length < 1 || raw.length > MAX_TARGETS) {
    throw new SpecError(`targets must list 1 to ${MAX_TARGETS} entries`);
  }
  const unique = new Map<string, Target>();
  raw.forEach((t: unknown, i) => {
    if (!isObject(t) || Object.keys(t).length !== 2 || !Object.hasOwn(t, "branch") || !Object.hasOwn(t, "variant")) {
      throw new SpecError(`targets[${i}] must have exactly 'branch' and 'variant'`);
    }
    const { branch, variant } = t;
    if (!BRANCHES.includes(branch as Branch) || !VARIANTS.includes(variant as Variant)) {
      throw new SpecError(`targets[${i}] is not a known branch/variant: ${JSON.stringify(t)}`);
    }
    unique.set(`${branch}/${variant}`, { branch: branch as Branch, variant: variant as Variant });
  });
  return [...unique.values()].sort(compareTargets);
}

export function validateAlias(alias: unknown): string {
  if (typeof alias !== "string" || !ALIAS_RE.test(alias) || alias.includes("--")) {
    throw new SpecError(
      "alias must be 3-40 lowercase letters, digits or single hyphens, starting and ending with a letter or digit",
    );
  }
  if (ID_RE.test(alias)) {
    throw new SpecError("alias must not look like a combo id");
  }
  if (RESERVED_ALIASES.has(alias)) {
    throw new SpecError(`alias '${alias}' is reserved`);
  }
  // biocpkg-combo-bioc2u-<x> is the bioc2u image of alias <x>.
  if (alias.startsWith("bioc2u-")) {
    throw new SpecError("alias must not start with 'bioc2u-'");
  }
  return alias;
}

/** Validates the contents of `specs/<id>.json`. */
export function parseComboFile(raw: unknown): ComboFile {
  if (!isObject(raw)) {
    throw new SpecError("combo file must be an object");
  }
  const extra = Object.keys(raw)
    .filter((key) => key !== "schema" && key !== "packages" && key !== "targets")
    .sort(compareCodePoints);
  if (extra.length > 0) {
    throw new SpecError(`combo file has unknown keys: ${JSON.stringify(extra)}`);
  }
  const spec = normalize({ schema: raw.schema, packages: raw.packages });
  return { ...spec, targets: normalizeTargets(raw.targets) };
}

/** Text of `specs/<id>.json`, formatted as `json.dumps(obj, indent=2, sort_keys=True) + "\n"`. */
export function comboFileText(spec: Spec, targets: readonly Target[]): string {
  const normalized = normalize(spec);
  const file = {
    packages: normalized.packages.map(({ deps, name, suggests }) => ({ deps, name, suggests })),
    schema: normalized.schema,
    targets: normalizeTargets(targets).map(({ branch, variant }) => ({ branch, variant })),
  };
  return `${JSON.stringify(file, null, 2)}\n`;
}

/** Text of `aliases/<alias>.json`, formatted like `comboFileText`. */
export function aliasFileText(id: string): string {
  if (!isComboId(id)) {
    throw new SpecError(`not a combo id: ${JSON.stringify(id)}`);
  }
  return `${JSON.stringify({ combo: id }, null, 2)}\n`;
}
