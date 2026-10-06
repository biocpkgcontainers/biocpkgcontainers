import { compareCodePoints } from "../shared/spec";
import type { BuildDispatch, BuildRun, Target } from "../shared/types";
import { BUILDER_PERMISSIONS, repoClient } from "./app";
import type { Env } from "./env";
import { repoPath, type GitHub } from "./github";
import { ApiFailure, logError } from "./http";
import { INDEX_WORKFLOW } from "./project";

interface WorkflowRun {
  id?: unknown;
  status?: unknown;
  conclusion?: unknown;
  html_url?: unknown;
  created_at?: unknown;
  display_title?: unknown;
}

export interface TitledRun {
  run: BuildRun;
  title: string;
}

function workflowPath(env: Env, workflow: string, ...rest: string[]): string {
  return repoPath(env.GITHUB_OWNER, env.BUILDER_REPO, "actions", "workflows", workflow, ...rest);
}

function uniqueSorted(values: readonly string[]): string[] {
  return [...new Set(values)].sort(compareCodePoints);
}

/** Inputs of `build.yml` that build one combo for the given targets. */
export function buildInputs(id: string, targets: readonly Target[]): Record<string, string> {
  return {
    scope: "combos",
    ids: JSON.stringify([id]),
    branches: uniqueSorted(targets.map((t) => t.branch)).join(","),
    variants: uniqueSorted(targets.map((t) => t.variant)).join(","),
  };
}

/** Starts a build of the combo; a failure leaves the combo to the next scheduled build. */
export async function dispatchBuild(
  gh: GitHub,
  env: Env,
  id: string,
  targets: readonly Target[],
): Promise<BuildDispatch> {
  try {
    const path = workflowPath(env, env.BUILD_WORKFLOW, "dispatches");
    const { status, data } = await gh.request<{ html_url?: unknown }>("POST", path, {
      body: { ref: env.BUILDER_BRANCH, inputs: buildInputs(id, targets) },
      expect: [200, 204],
    });
    const runUrl = status === 200 && typeof data?.html_url === "string" ? data.html_url : null;
    return { dispatched: true, run_url: runUrl, reason: "dispatched" };
  } catch (error) {
    if (error instanceof ApiFailure) {
      logError("dispatch_failed", { id });
      return { dispatched: false, run_url: null, reason: "dispatch_failed" };
    }
    throw error;
  }
}

function toRun(run: WorkflowRun): BuildRun | null {
  const { id, status, conclusion, html_url, created_at } = run;
  if (
    typeof id !== "number" ||
    typeof status !== "string" ||
    (conclusion !== null && typeof conclusion !== "string") ||
    typeof html_url !== "string" ||
    typeof created_at !== "string"
  ) {
    return null;
  }
  return { id, status, conclusion, html_url, created_at };
}

/** Recent dispatched builds with their run names. */
export async function recentRuns(gh: GitHub, env: Env): Promise<TitledRun[]> {
  const query = new URLSearchParams({ event: "workflow_dispatch", per_page: "50" });
  const path = `${workflowPath(env, env.BUILD_WORKFLOW, "runs")}?${query}`;
  const { data } = await gh.request<{ workflow_runs?: unknown }>("GET", path);
  const runs = Array.isArray(data?.workflow_runs) ? (data.workflow_runs as WorkflowRun[]) : [];
  return runs.flatMap((run) => {
    const parsed = toRun(run);
    return parsed !== null && typeof run.display_title === "string" ? [{ run: parsed, title: run.display_title }] : [];
  });
}

/** The runs whose run name mentions the combo id. */
export function comboRuns(runs: readonly TitledRun[], id: string): BuildRun[] {
  return runs.filter(({ title }) => title.includes(id)).map(({ run }) => run);
}

/** Re-enables scheduled workflows, which GitHub disables after 60 days without repository activity. */
export async function enableWorkflows(env: Env): Promise<void> {
  const gh = await repoClient(env, env.BUILDER_REPO, BUILDER_PERMISSIONS);
  const results = await Promise.allSettled(
    [env.BUILD_WORKFLOW, INDEX_WORKFLOW].map((workflow) =>
      gh.request("PUT", workflowPath(env, workflow, "enable"), { expect: [204] }),
    ),
  );
  if (results.some((result) => result.status === "rejected")) {
    throw new Error("could not enable every scheduled workflow");
  }
}
