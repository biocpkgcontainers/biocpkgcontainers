export type Branch = "devel" | "release";
export type Variant = "bioc2u" | "bioconductor";
export type ImageKind = "package" | "combo";

export interface SpecEntry {
  name: string;
  deps: boolean;
  suggests: boolean;
}

export interface Spec {
  schema: 1;
  packages: SpecEntry[];
}

export interface Target {
  branch: Branch;
  variant: Variant;
}

/** Contents of `specs/<id>.json` in the combos repository. */
export interface ComboFile extends Spec {
  targets: Target[];
}

/** Contents of `aliases/<alias>.json` in the combos repository. */
export interface AliasFile {
  combo: string;
}

/* Package index files served from the `data` branch. */

/** `[name, version, repoIdx, title, flags]`; `repoIdx` points into `PackageIndex.repos`. */
export type IndexRow = [name: string, version: string, repoIdx: number, title: string, flags: number];

export const FLAG_UNRESOLVABLE = 1;
export const FLAG_DEPRECATED = 2;

export interface PackageIndex {
  schema: 1;
  branch: Branch;
  bioc_version: string;
  generated: string;
  /** Source repository names, such as `BioCsoft`, `BioCann`, `BioCexp` or `CRAN`. */
  repos: string[];
  packages: IndexRow[];
}

/** Adjacency lists aligned with `PackageIndex.packages`; base packages and R are excluded. */
export interface DepsIndex {
  schema: 1;
  strong: number[][];
  suggests: number[][];
}

export interface NamesIndex {
  schema: 1;
  bioc_version: string;
  bioc2u: boolean;
  names: string[];
}

export interface BranchMeta {
  bioc_version: string;
  bioc2u: boolean;
}

export interface MetaIndex {
  generated: string;
  branches: Record<Branch, BranchMeta>;
}

/* Worker API. */

export type ImageTemplates = Record<ImageKind, Record<Variant, string>>;

export interface Limits {
  max_selected: number;
  max_install: number;
  max_targets: number;
}

export interface ConfigResponse {
  requests_enabled: boolean;
  turnstile_sitekey: string;
  registry: string;
  images: ImageTemplates;
  limits: Limits;
  builder_repo: string;
  combos_repo: string;
}

export interface ComboRequest {
  packages: SpecEntry[];
  targets: Target[];
  alias: string | null;
  turnstile: string;
}

export interface TargetImages {
  branch: Branch;
  variant: Variant;
  refs: string[];
}

/**
 * `up_to_date`: the combo already had every requested target, so nothing was dispatched.
 * `dispatch_failed`: the combo was saved but its build did not start; the scheduled build picks it up.
 */
export type BuildReason = "dispatched" | "up_to_date" | "dispatch_failed";

export interface BuildDispatch {
  dispatched: boolean;
  run_url: string | null;
  reason: BuildReason;
}

export type AliasState = "approved" | "pending";

export interface AliasStatus {
  name: string;
  state: AliasState;
  pr_url: string | null;
}

export interface ComboRequestResponse {
  id: string;
  created: boolean;
  targets: Target[];
  images: TargetImages[];
  status_url: string;
  build: BuildDispatch;
  alias: AliasStatus | null;
}

export interface PendingAlias {
  name: string;
  pr_url: string;
}

export interface BuildRun {
  id: number;
  status: string;
  conclusion: string | null;
  html_url: string;
  created_at: string;
}

/** Images of a target, with whether the first tag under the combo id can be pulled anonymously. */
export interface TargetImageStatus extends TargetImages {
  available: boolean;
  /** `org.opencontainers.image.created` of that image when its manifest carries the annotation. */
  created: string | null;
}

/** `GET /api/images?ref=<ref>`: whether an image can be pulled without signing in. */
export interface ImageAvailability {
  ref: string;
  available: boolean;
  /** `org.opencontainers.image.created` of the image when its manifest carries the annotation. */
  created: string | null;
}

export interface ComboResponse {
  id: string;
  spec: Spec;
  targets: Target[];
  aliases: string[];
  pending_aliases: PendingAlias[];
  images: TargetImageStatus[];
  runs: BuildRun[];
}

export type ApiErrorStatus = 400 | 403 | 404 | 405 | 409 | 413 | 415 | 429 | 502 | 503;

/** `daily_limit`: no more new combos are accepted until 00:00 UTC (status 429). */
export type ApiErrorCode = "daily_limit";

export interface ApiError {
  error: {
    /** The HTTP status, or a name for an error that clients handle on its own. */
    code: ApiErrorStatus | ApiErrorCode;
    message: string;
  };
}

export type IndexFileName =
  | `index-${Branch}.json`
  | `deps-${Branch}.json`
  | `names-${Branch}.json`
  | "meta.json";
