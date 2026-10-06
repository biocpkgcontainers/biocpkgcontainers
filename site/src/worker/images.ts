import type { Branch, BranchMeta, ImageKind, Target, TargetImages } from "../shared/types";
import { registryNamespace, type Env } from "./env";
import { IMAGE_TEMPLATES, TAG_TEMPLATES } from "./project";

export type BranchVersions = Partial<Record<Branch, BranchMeta>>;

/** `RELEASE_3_23` for release 3.23; `devel` for devel. */
export function biocBranch(branch: Branch, version: string | undefined): string | null {
  if (branch === "devel") {
    return "devel";
  }
  return version === undefined ? null : `RELEASE_${version.replace(".", "_")}`;
}

/** Tags pushed for a branch; templated tags are left out while the branch version is unknown. */
export function branchTags(branch: Branch, versions: BranchVersions): string[] {
  const version = versions[branch]?.bioc_version;
  const values: Record<string, string | null> = {
    branch,
    version: version ?? null,
    bioc_branch: biocBranch(branch, version),
  };
  const tags = TAG_TEMPLATES[branch].flatMap((template) => {
    let complete = true;
    const tag = template.replace(/\{(\w+)\}/g, (_, name: string) => {
      const value = values[name];
      if (value === null || value === undefined) {
        complete = false;
        return "";
      }
      return value;
    });
    return complete ? [tag] : [];
  });
  return [...new Set(tags)];
}

export function imageRepository(env: Env, kind: ImageKind, target: Target, id: string): string {
  const name = IMAGE_TEMPLATES[kind][target.variant].replace("{lid}", id.toLowerCase());
  return `${registryNamespace(env)}/${name}`;
}

/** Image references of a combo for each target, under its id and every listed alias. */
export function comboImages(
  env: Env,
  ids: readonly string[],
  targets: readonly Target[],
  versions: BranchVersions,
): TargetImages[] {
  return targets.map((target) => {
    const tags = branchTags(target.branch, versions);
    const refs = ids.flatMap((id) => {
      const repository = imageRepository(env, "combo", target, id);
      return tags.map((tag) => `${repository}:${tag}`);
    });
    return { branch: target.branch, variant: target.variant, refs };
  });
}
