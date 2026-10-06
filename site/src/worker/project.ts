import project from "../../../config/project.json";
import type { Branch, ImageTemplates, Limits } from "../shared/types";

export const REGISTRY: string = project.registry;
export const IMAGE_TEMPLATES: ImageTemplates = project.images;
export const TAG_TEMPLATES: Readonly<Record<Branch, readonly string[]>> = project.tags;
export const LIMITS: Limits = project.limits;
export const INDEX_WORKFLOW: string = project.github.index_workflow;
export const DATA_BRANCH: string = project.github.data_branch;
