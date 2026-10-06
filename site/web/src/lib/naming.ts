import type { Branch, ImageKind, Variant } from "../../../src/shared/types";
import { TAG_TEMPLATES, type Naming } from "./project";

const VERSION_RE = /^(\d+)\.(\d+)$/;
// Registry host[:port], lowercase path components, and an OCI tag.
const REF_RE = /^([a-z0-9.-]+(?::\d+)?)\/([a-z0-9]+(?:[._-][a-z0-9]+)*(?:\/[a-z0-9]+(?:[._-][a-z0-9]+)*)*):([A-Za-z0-9_][A-Za-z0-9._-]{0,127})$/;

/** Git branch of a Bioconductor version, for example `RELEASE_3_23` or `devel`. */
export function biocBranch(branch: Branch, version: string | null): string | null {
  if (branch === "devel") {
    return "devel";
  }
  const match = VERSION_RE.exec(version ?? "");
  return match ? `RELEASE_${match[1]}_${match[2]}` : null;
}

/** Tags pushed for a branch; templates that need an unknown version are left out. */
export function tagsFor(
  branch: Branch,
  version: string | null,
  templates: Readonly<Record<Branch, readonly string[]>> = TAG_TEMPLATES,
): string[] {
  const values: Record<string, string | null> = {
    branch,
    version: version !== null && VERSION_RE.test(version) ? version : null,
    bioc_branch: biocBranch(branch, version),
  };
  const tags: string[] = [];
  for (const template of templates[branch]) {
    let complete = true;
    const tag = template.replace(/\{(\w+)\}/g, (_match, key: string) => {
      const value = values[key];
      if (value == null) {
        complete = false;
        return "";
      }
      return value;
    });
    if (complete && !tags.includes(tag)) {
      tags.push(tag);
    }
  }
  return tags;
}

export function repositoryName(naming: Naming, kind: ImageKind, variant: Variant, id: string): string {
  return naming.images[kind][variant].replace("{lid}", id.toLowerCase());
}

export function imageRefs(
  naming: Naming,
  kind: ImageKind,
  variant: Variant,
  id: string,
  branch: Branch,
  version: string | null,
): string[] {
  const repository = `${naming.registry}/${repositoryName(naming, kind, variant, id)}`;
  return tagsFor(branch, version).map((tag) => `${repository}:${tag}`);
}

/** The references among `refs` that belong to the image repository of `id`, whatever the registry. */
export function refsOf(
  naming: Naming,
  kind: ImageKind,
  variant: Variant,
  id: string,
  refs: readonly string[],
): string[] {
  const suffix = `/${repositoryName(naming, kind, variant, id)}`;
  return refs.filter((ref) => ref.slice(0, ref.lastIndexOf(":")).endsWith(suffix));
}

export interface RefGroup {
  /** The end of the repository name that sets it apart from the other groups, such as an id or an alias. */
  name: string;
  refs: string[];
}

/** Groups references by repository, in order of first appearance. */
export function groupRefs(refs: readonly string[]): RefGroup[] {
  const groups = new Map<string, string[]>();
  for (const ref of refs) {
    const colon = ref.lastIndexOf(":");
    const repository = colon < 0 ? ref : ref.slice(0, colon);
    groups.set(repository, [...(groups.get(repository) ?? []), ref]);
  }
  const repositories = [...groups.keys()];
  const names = repositories.map((repository) => repository.slice(repository.lastIndexOf("/") + 1));
  let shared = names.length > 1 ? names[0]! : "";
  for (const name of names) {
    while (!name.startsWith(shared)) {
      shared = shared.slice(0, -1);
    }
  }
  shared = shared.slice(0, shared.lastIndexOf("-") + 1);
  let labels = names.map((name) => name.slice(shared.length));
  if (new Set(labels).size < labels.length) {
    labels = repositories;
  }
  return [...groups.values()].map((group, i) => ({ name: labels[i]!, refs: group }));
}

export interface RefParts {
  registry: string;
  repository: string;
  tag: string;
}

/** Splits `host/owner/name:tag` into registry with owner, repository name and tag. */
export function splitRef(ref: string): RefParts | null {
  const match = REF_RE.exec(ref);
  if (!match) {
    return null;
  }
  const [, host = "", path = "", tag = ""] = match;
  const slash = path.lastIndexOf("/");
  return {
    registry: slash < 0 ? host : `${host}/${path.slice(0, slash)}`,
    repository: path.slice(slash + 1),
    tag,
  };
}

/** `docker pull` command for a reference, or null when the reference is not a plain image tag. */
export function pullCommand(ref: string): string | null {
  return REF_RE.test(ref) ? `docker pull ${ref}` : null;
}
