import type {
  BuildReason,
  BuildRun,
  ComboRequestResponse,
  ComboResponse,
  TargetImageStatus,
} from "../../../src/shared/types";

export type RunTone = "neutral" | "accent" | "highlight" | "danger" | "running";

export interface RunStatus {
  label: string;
  tone: RunTone;
  /** True while GitHub has not finished the run. */
  active: boolean;
}

const WAITING = new Set(["queued", "waiting", "pending", "requested"]);

const CONCLUSIONS: Record<string, { label: string; tone: RunTone }> = {
  success: { label: "Succeeded", tone: "accent" },
  failure: { label: "Failed", tone: "danger" },
  timed_out: { label: "Timed out", tone: "danger" },
  startup_failure: { label: "Failed to start", tone: "danger" },
  cancelled: { label: "Cancelled", tone: "neutral" },
  skipped: { label: "Skipped", tone: "neutral" },
  neutral: { label: "Finished", tone: "neutral" },
  stale: { label: "Stale", tone: "neutral" },
  action_required: { label: "Needs approval", tone: "highlight" },
};

export function runStatus(run: Pick<BuildRun, "status" | "conclusion">): RunStatus {
  if (run.status === "in_progress") {
    return { label: "Running", tone: "running", active: true };
  }
  if (WAITING.has(run.status)) {
    return { label: "Queued", tone: "highlight", active: true };
  }
  if (run.status === "completed") {
    const known = run.conclusion ? CONCLUSIONS[run.conclusion] : undefined;
    return { ...(known ?? { label: "Finished", tone: "neutral" }), active: false };
  }
  return { label: run.status || "Unknown", tone: "neutral", active: false };
}

export function anyActive(runs: readonly Pick<BuildRun, "status" | "conclusion">[]): boolean {
  return runs.some((run) => runStatus(run).active);
}

const REASONS: readonly BuildReason[] = ["dispatched", "up_to_date", "dispatch_failed"];

/** The build outcome of a request; derived from `dispatched` when `reason` is missing. */
export function requestOutcome(result: Pick<ComboRequestResponse, "created" | "build">): BuildReason {
  const { reason, dispatched } = result.build;
  if (REASONS.includes(reason)) {
    return reason;
  }
  if (dispatched) {
    return "dispatched";
  }
  return result.created ? "dispatch_failed" : "up_to_date";
}

export type ImageState = "available" | "building" | "missing";

export const IMAGE_STATES: Record<ImageState, { label: string; tone: RunTone }> = {
  available: { label: "Available", tone: "accent" },
  building: { label: "Building or queued", tone: "running" },
  missing: { label: "Not built yet", tone: "neutral" },
};

/** "building" while a run named after the combo is unfinished; runs named after other combos can build it too. */
export function imageState(
  image: Pick<TargetImageStatus, "available">,
  runs: readonly Pick<BuildRun, "status" | "conclusion">[],
): ImageState {
  if (image.available) {
    return "available";
  }
  return anyActive(runs) ? "building" : "missing";
}

/** Whether an image is missing or a run is unfinished. */
export function awaitingBuild(combo: Pick<ComboResponse, "images" | "runs">): boolean {
  return combo.images.some((image) => !image.available) || anyActive(combo.runs);
}

export const RUN_REFRESH_MS = 30_000;
export const IDLE_REFRESH_MS = 5 * 60_000;
const IDLE_FAST_MS = 5 * 60_000;
const IDLE_LIMIT_MS = 60 * 60_000;

/**
 * Milliseconds between refreshes of the status page, or null when it stops refreshing.
 * `idle` is how long the page has shown missing images and no unfinished run of the combo.
 * A run started for another combination can build those images, so the page refreshes every
 * 30 seconds for the first 5 minutes of that time and every 5 minutes up to an hour.
 */
export function refreshDelay(combo: Pick<ComboResponse, "images" | "runs">, idle: number): number | null {
  if (anyActive(combo.runs)) {
    return RUN_REFRESH_MS;
  }
  if (!awaitingBuild(combo)) {
    return null;
  }
  if (idle < IDLE_FAST_MS) {
    return RUN_REFRESH_MS;
  }
  return idle < IDLE_LIMIT_MS ? IDLE_REFRESH_MS : null;
}
