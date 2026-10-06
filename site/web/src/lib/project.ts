import project from "../../../../config/project.json";
import { normalizeTargets } from "../../../src/shared/spec";
import type { Branch, ImageTemplates, Limits, Target } from "../../../src/shared/types";

/** Registry prefix and repository templates used to name images. */
export interface Naming {
  /** Registry and owner, for example `ghcr.io/biocpkgcontainers`. */
  registry: string;
  images: ImageTemplates;
}

export const DEFAULT_NAMING: Naming = {
  registry: `${project.registry}/${project.github.owner}`,
  images: project.images,
};

export const TAG_TEMPLATES: Readonly<Record<Branch, readonly string[]>> = project.tags;

/** Branch and base combinations that get a per-package image. */
export const PACKAGE_TARGETS: readonly Target[] = normalizeTargets(project.package_targets);

/** Source repositories whose packages get a per-package image. */
export const PACKAGE_REPOS: ReadonlySet<string> = new Set(project.package_repos);

export const DEFAULT_LIMITS: Limits = project.limits;

const github = `https://github.com/${project.github.owner}`;

export const LINKS = {
  builder: `${github}/${project.github.builder_repo}`,
  combos: `${github}/${project.github.combos_repo}`,
};

export const BASE_IMAGES = {
  bioconductor: "ghcr.io/bioconductor/bioconductor",
  bioc2u: "ghcr.io/bioconductor/bioc2u-user",
} as const;
