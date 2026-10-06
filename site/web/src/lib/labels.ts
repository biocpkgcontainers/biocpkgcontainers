import type { Branch, MetaIndex, Target, Variant } from "../../../src/shared/types";

export const BRANCH_ORDER: readonly Branch[] = ["release", "devel"];
export const VARIANT_ORDER: readonly Variant[] = ["bioconductor", "bioc2u"];

export function versionOf(meta: MetaIndex | null | undefined, branch: Branch): string | null {
  const version = meta?.branches[branch]?.bioc_version;
  return typeof version === "string" && version !== "" ? version : null;
}

export function branchLabel(branch: Branch, version: string | null = null): string {
  const name = branch === "release" ? "Release" : "Devel";
  return version ? `${name} ${version}` : name;
}

export function variantLabel(variant: Variant): string {
  return variant === "bioconductor" ? "Bioconductor" : "bioc2u";
}

export function targetLabel(target: Target, meta: MetaIndex | null | undefined): string {
  return `${branchLabel(target.branch, versionOf(meta, target.branch))}, ${variantLabel(target.variant)} base`;
}

/** Release before devel, Bioconductor before bioc2u. */
export function displayOrder<T extends Target>(targets: readonly T[]): T[] {
  return [...targets].sort(
    (a, b) =>
      BRANCH_ORDER.indexOf(a.branch) - BRANCH_ORDER.indexOf(b.branch) ||
      VARIANT_ORDER.indexOf(a.variant) - VARIANT_ORDER.indexOf(b.variant),
  );
}
