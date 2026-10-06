import {
  BRANCHES,
  compareCodePoints,
  isValidPackageName,
  MAX_PACKAGES,
  MAX_TARGETS,
  normalize,
  normalizeTargets,
  SpecError,
  validateAlias,
  VARIANTS,
} from "../shared/spec";
import type { Branch, Spec, SpecEntry, Target, Variant } from "../shared/types";
import { ApiFailure } from "./http";
import { LIMITS } from "./project";

export interface ComboRequestInput {
  spec: Spec;
  targets: Target[];
  alias: string | null;
  turnstile: string;
}

const REQUEST_KEYS: ReadonlySet<string> = new Set(["packages", "targets", "alias", "turnstile"]);
const ENTRY_KEYS: ReadonlySet<string> = new Set(["name", "deps", "suggests"]);
const TARGET_KEYS: ReadonlySet<string> = new Set(["branch", "variant"]);
const MAX_TURNSTILE_TOKEN = 2048;

type JsonObject = Record<string, unknown>;

function invalid(message: string): ApiFailure {
  return new ApiFailure(400, message);
}

function isObject(value: unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function hasOnlyKeys(value: JsonObject, allowed: ReadonlySet<string>): boolean {
  return Object.keys(value).every((key) => allowed.has(key));
}

function parseEntry(raw: unknown, index: number): SpecEntry {
  if (!isObject(raw) || !hasOnlyKeys(raw, ENTRY_KEYS)) {
    throw invalid(`packages[${index}] must be an object with name, deps and suggests`);
  }
  if (!isValidPackageName(raw.name)) {
    throw invalid(`packages[${index}].name is not a valid R package name`);
  }
  if (typeof raw.deps !== "boolean" || typeof raw.suggests !== "boolean") {
    throw invalid(`packages[${index}].deps and .suggests must be true or false`);
  }
  return { name: raw.name, deps: raw.deps, suggests: raw.suggests };
}

function parsePackages(raw: unknown): Spec {
  const max = Math.min(LIMITS.max_selected, MAX_PACKAGES);
  if (!Array.isArray(raw) || raw.length < 1 || raw.length > max) {
    throw invalid(`packages must list 1 to ${max} entries`);
  }
  const entries = raw.map(parseEntry);
  const seen = new Set<string>();
  const duplicates = new Set<string>();
  for (const { name } of entries) {
    (seen.has(name) ? duplicates : seen).add(name);
  }
  if (duplicates.size > 0) {
    throw invalid(`duplicate packages: ${[...duplicates].sort(compareCodePoints).join(", ")}`);
  }
  return normalize({ schema: 1, packages: entries });
}

function parseTargets(raw: unknown): Target[] {
  const max = Math.min(LIMITS.max_targets, MAX_TARGETS);
  if (!Array.isArray(raw) || raw.length < 1 || raw.length > max) {
    throw invalid(`targets must list 1 to ${max} entries`);
  }
  raw.forEach((target: unknown, index) => {
    const known =
      isObject(target) &&
      hasOnlyKeys(target, TARGET_KEYS) &&
      BRANCHES.includes(target.branch as Branch) &&
      VARIANTS.includes(target.variant as Variant);
    if (!known) {
      throw invalid(`targets[${index}] must name a known branch and variant`);
    }
  });
  return normalizeTargets(raw);
}

function parseAlias(raw: unknown): string | null {
  if (raw === undefined || raw === null || raw === "") {
    return null;
  }
  try {
    return validateAlias(raw);
  } catch (error) {
    // Messages of validateAlias quote the alias only after it matched the alias pattern.
    throw invalid(error instanceof SpecError ? error.message : "alias is not valid");
  }
}

/** Parses and validates the body of `POST /api/requests`. */
export function parseComboRequest(text: string): ComboRequestInput {
  let body: unknown;
  try {
    body = JSON.parse(text);
  } catch {
    throw invalid("request body is not valid JSON");
  }
  if (!isObject(body)) {
    throw invalid("request body must be a JSON object");
  }
  if (!hasOnlyKeys(body, REQUEST_KEYS)) {
    throw invalid("request body has unknown fields");
  }
  const spec = parsePackages(body.packages);
  const targets = parseTargets(body.targets);
  const alias = parseAlias(body.alias);
  const turnstile = body.turnstile;
  if (typeof turnstile !== "string" || turnstile.length === 0 || turnstile.length > MAX_TURNSTILE_TOKEN) {
    throw invalid("turnstile token is missing or invalid");
  }
  return { spec, targets, alias, turnstile };
}
