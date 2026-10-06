import { describe, expect, it } from "vitest";
import type { BuildDispatch, TargetImageStatus } from "../../../src/shared/types";
import {
  anyActive,
  awaitingBuild,
  IDLE_REFRESH_MS,
  imageState,
  refreshDelay,
  requestOutcome,
  RUN_REFRESH_MS,
  runStatus,
} from "./runs";

describe("runStatus", () => {
  it.each([
    [{ status: "queued", conclusion: null }, "Queued", true],
    [{ status: "in_progress", conclusion: null }, "Running", true],
    [{ status: "completed", conclusion: "success" }, "Succeeded", false],
    [{ status: "completed", conclusion: "failure" }, "Failed", false],
    [{ status: "completed", conclusion: "cancelled" }, "Cancelled", false],
    [{ status: "completed", conclusion: "something_new" }, "Finished", false],
  ])("labels %j", (run, label, active) => {
    expect(runStatus(run)).toMatchObject({ label, active });
  });

  it("is active while any run is unfinished", () => {
    expect(anyActive([{ status: "completed", conclusion: "success" }])).toBe(false);
    expect(anyActive([{ status: "completed", conclusion: "success" }, { status: "waiting", conclusion: null }])).toBe(true);
  });
});

describe("requestOutcome", () => {
  it.each(["dispatched", "up_to_date", "dispatch_failed"] as const)("is the reason %s", (reason) => {
    expect(requestOutcome({ created: false, build: { dispatched: reason === "dispatched", run_url: null, reason } })).toBe(reason);
  });

  it.each([
    [true, true, "dispatched"],
    [false, true, "dispatched"],
    [true, false, "dispatch_failed"],
    [false, false, "up_to_date"],
  ] as const)("without a reason, created %j and dispatched %j is %s", (created, dispatched, outcome) => {
    const build = { dispatched, run_url: null } as unknown as BuildDispatch;
    expect(requestOutcome({ created, build })).toBe(outcome);
  });
});

describe("imageState", () => {
  const queued = { status: "queued", conclusion: null };
  const failed = { status: "completed", conclusion: "failure" };

  it("is available once the image is published, whatever the runs", () => {
    expect(imageState({ available: true }, [queued])).toBe("available");
  });

  it("is building while a run is unfinished", () => {
    expect(imageState({ available: false }, [failed, queued])).toBe("building");
  });

  it("is missing without an unfinished run", () => {
    expect(imageState({ available: false }, [failed])).toBe("missing");
    expect(imageState({ available: false }, [])).toBe("missing");
  });
});

describe("awaitingBuild", () => {
  const image = (available: boolean): TargetImageStatus => ({
    branch: "release",
    variant: "bioconductor",
    refs: [],
    available,
    created: null,
  });

  it("waits while any image is missing", () => {
    expect(awaitingBuild({ images: [image(true), image(false)], runs: [] })).toBe(true);
  });

  it("waits while a run is unfinished", () => {
    const run = { id: 1, status: "in_progress", conclusion: null, html_url: "", created_at: "" };
    expect(awaitingBuild({ images: [image(true)], runs: [run] })).toBe(true);
  });

  it("stops once every image is published and no run is unfinished", () => {
    expect(awaitingBuild({ images: [image(true)], runs: [] })).toBe(false);
  });
});

describe("refreshDelay", () => {
  const MINUTE = 60_000;
  const image = (available: boolean): TargetImageStatus => ({
    branch: "release",
    variant: "bioconductor",
    refs: [],
    available,
    created: null,
  });
  const run = (status: string) => ({ id: 1, status, conclusion: null, html_url: "", created_at: "" });

  it("refreshes every 30 seconds while a run is unfinished, however long the page waited", () => {
    expect(refreshDelay({ images: [image(false)], runs: [run("in_progress")] }, 0)).toBe(RUN_REFRESH_MS);
    expect(refreshDelay({ images: [image(true)], runs: [run("queued")] }, 600 * MINUTE)).toBe(RUN_REFRESH_MS);
  });

  it("slows down and then stops while images are missing without an unfinished run", () => {
    const combo = { images: [image(true), image(false)], runs: [] };
    expect(refreshDelay(combo, 0)).toBe(RUN_REFRESH_MS);
    expect(refreshDelay(combo, 5 * MINUTE)).toBe(IDLE_REFRESH_MS);
    expect(refreshDelay(combo, 59 * MINUTE)).toBe(IDLE_REFRESH_MS);
    expect(refreshDelay(combo, 60 * MINUTE)).toBeNull();
  });

  it("stops once every image is published and no run is unfinished", () => {
    expect(refreshDelay({ images: [image(true)], runs: [] }, 0)).toBeNull();
  });
});
