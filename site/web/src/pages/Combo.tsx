import { useEffect, useRef, useState } from "preact/hooks";
import { ApiFailure, getCombo, metaResource } from "../api";
import { Chip, ExternalLink } from "../components/Controls";
import { CopyButton } from "../components/Copy";
import { Icon } from "../components/Icon";
import { EmptyState, ErrorState, Skeleton } from "../components/States";
import { TargetHead, TargetImage } from "../components/TargetImage";
import { dataOf, useDocumentTitle, useNaming, useResource } from "../hooks";
import { formatDate, formatRelative, plural } from "../lib/format";
import { displayOrder, targetLabel } from "../lib/labels";
import { refsOf } from "../lib/naming";
import { anyActive, awaitingBuild, IMAGE_STATES, imageState, refreshDelay, runStatus, type ImageState } from "../lib/runs";
import { githubUrl } from "../lib/urls";
import { Link } from "../router";
import type { BuildRun, ComboResponse, MetaIndex, TargetImageStatus } from "../../../src/shared/types";

type State =
  | { status: "loading" }
  | { status: "missing" }
  | { status: "error"; error: ApiFailure }
  | {
      status: "ready";
      data: ComboResponse;
      refreshing: boolean;
      refreshError: boolean;
      /** Start of the current stretch of responses without an unfinished run; `restart` resets it. */
      idleSince: number | null;
    };

/** The combo status with functions that refresh it and that restart automatic refreshes. */
function useCombo(id: string): [State, () => void, () => void] {
  const [state, setState] = useState<State>({ status: "loading" });
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    setState({ status: "loading" });
  }, [id]);

  useEffect(() => {
    const controller = new AbortController();
    setState((previous) => (previous.status === "ready" ? { ...previous, refreshing: true } : previous));
    getCombo(id, controller.signal).then(
      (data) =>
        setState((previous) => {
          const idle = previous.status === "ready" ? previous.idleSince : null;
          const idleSince = anyActive(data.runs) ? null : (idle ?? Date.now());
          return { status: "ready", data, refreshing: false, refreshError: false, idleSince };
        }),
      (error: unknown) => {
        if (controller.signal.aborted) {
          return;
        }
        const failure = error instanceof ApiFailure ? error : new ApiFailure(0, "The status could not be loaded.");
        setState((previous) => {
          if (previous.status === "ready") {
            return { ...previous, refreshing: false, refreshError: true };
          }
          return failure.status === 404 ? { status: "missing" } : { status: "error", error: failure };
        });
      },
    );
    return () => controller.abort();
  }, [id, attempt]);

  const reload = () => setAttempt((n) => n + 1);
  const restart = () => {
    setState((previous) => (previous.status === "ready" ? { ...previous, idleSince: null } : previous));
    reload();
  };
  return [state, reload, restart];
}

/**
 * Calls `refresh` `delay` milliseconds after the last change of `version` while the tab is
 * visible; a null `delay` stops it. A tab shown again after that time refreshes at once.
 */
function useAutoRefresh(delay: number | null, refresh: () => void, version: unknown): void {
  useEffect(() => {
    if (delay === null) {
      return;
    }
    const changed = Date.now();
    let timer: number | undefined;
    const schedule = () => {
      window.clearTimeout(timer);
      if (!document.hidden) {
        timer = window.setTimeout(refresh, Math.max(0, changed + delay - Date.now()));
      }
    };
    schedule();
    document.addEventListener("visibilitychange", schedule);
    return () => {
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", schedule);
    };
  }, [delay, version]);
}

function every(ms: number): string {
  return ms < 60_000 ? plural(ms / 1000, "second", "seconds") : plural(ms / 60_000, "minute", "minutes");
}

const STATE_NOTES: Record<Exclude<ImageState, "available">, string> = {
  building: "A build is queued or running.",
  missing:
    "The next build started by a request, or the daily scheduled build, picks it up. " +
    "An image whose build keeps failing is retried less often.",
};

function ImageRow({ image, label, state }: { image: TargetImageStatus; label: string; state: ImageState }) {
  const status = <Chip tone={IMAGE_STATES[state].tone}>{IMAGE_STATES[state].label}</Chip>;
  if (state === "available") {
    const built = image.created ? formatDate(image.created) : "";
    return (
      <TargetImage label={label} refs={image.refs} status={status}>
        {image.created && built !== "" && (
          <p class="target-image__note">
            Built{" "}
            <time dateTime={image.created} title={built}>
              {formatRelative(image.created)}
            </time>
          </p>
        )}
      </TargetImage>
    );
  }
  return (
    <div class="target-image">
      <TargetHead label={label} status={status} />
      <p class="target-image__note">{STATE_NOTES[state]}</p>
      {image.refs[0] && (
        <p class="target-image__note">
          Pull it as <code>{image.refs[0]}</code> once it is published.
        </p>
      )}
    </div>
  );
}

function RunRow({ run }: { run: BuildRun }) {
  const status = runStatus(run);
  const url = githubUrl(run.html_url);
  return (
    <li class="run">
      <Chip tone={status.tone}>{status.label}</Chip>
      <time class="run__time" dateTime={run.created_at} title={formatDate(run.created_at)}>
        Started {formatRelative(run.created_at)}
      </time>
      {url ? (
        <ExternalLink href={url} class="run__link">
          Run {run.id}
        </ExternalLink>
      ) : (
        <span class="run__link">Run {run.id}</span>
      )}
    </li>
  );
}

function ComboIntro({ data, meta }: { data: ComboResponse; meta: MetaIndex | null }) {
  return (
    <>
      <p>
        {plural(data.spec.packages.length, "package", "packages")} requested for{" "}
        {displayOrder(data.targets).map((t) => targetLabel(t, meta)).join("; ")}.
      </p>
      {data.aliases.length > 0 && (
        <p class="combo-head__aliases">
          Also named{" "}
          {data.aliases.map((alias) => (
            <code key={alias} class="alias-name">
              {alias}
            </code>
          ))}
        </p>
      )}
    </>
  );
}

function ComboView({
  data,
  meta,
  refreshing,
  refreshError,
  delay,
  onCheck,
}: {
  data: ComboResponse;
  meta: MetaIndex | null;
  refreshing: boolean;
  refreshError: boolean;
  delay: number | null;
  onCheck: () => void;
}) {
  const naming = useNaming();
  const runs = [...data.runs].sort((a, b) => Date.parse(b.created_at) - Date.parse(a.created_at));
  const replaced = runs.some((run) => run.conclusion === "cancelled");
  const aliasRefs = (alias: string) =>
    displayOrder(data.images).flatMap((image) =>
      refsOf(naming, "combo", image.variant, alias, image.refs).slice(0, 1),
    );

  return (
    <div class="combo-grid">
      <section class="card combo-section" aria-labelledby="images-title">
        <div class="combo-section__head">
          <h2 id="images-title">Images</h2>
          {delay !== null ? (
            <p class="live" role="status">
              <span class="live__dot" aria-hidden="true" />
              {refreshing ? "Checking for updates" : `Updates every ${every(delay)}`}
            </p>
          ) : (
            awaitingBuild(data) && (
              <button type="button" class="btn btn--secondary btn--small" onClick={onCheck} disabled={refreshing}>
                Check again
              </button>
            )
          )}
        </div>
        {refreshError && <p class="fact__error">The latest update failed; this page may be out of date.</p>}
        {data.images.length === 0 ? (
          <p class="muted">No images are listed for this combination yet.</p>
        ) : (
          <div>
            {displayOrder(data.images).map((image) => (
              <ImageRow
                key={`${image.branch}/${image.variant}`}
                image={image}
                label={targetLabel(image, meta)}
                state={imageState(image, data.runs)}
              />
            ))}
          </div>
        )}
      </section>

      <section class="card combo-section" aria-labelledby="spec-title">
        <h2 id="spec-title">Packages</h2>
        <div class="table-scroll">
          <table class="table table--compact">
            <thead>
              <tr>
                <th scope="col">Package</th>
                <th scope="col">Dependencies</th>
                <th scope="col">Suggests</th>
              </tr>
            </thead>
            <tbody>
              {data.spec.packages.map((entry) => (
                <tr key={entry.name}>
                  <th scope="row">
                    <code>{entry.name}</code>
                  </th>
                  <td>
                    <Flag on={entry.deps} />
                  </td>
                  <td>
                    <Flag on={entry.suggests} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <section class="card combo-section" aria-labelledby="builds-title">
        <h2 id="builds-title">Build runs</h2>
        <p class="field__note">
          Runs started by requests for this combination. A run builds every requested combination that has no image
          yet, so this one can also be built by a run started for another combination.
          {replaced && " A queued run is cancelled when a newer one takes its place."}
        </p>
        {runs.length === 0 ? (
          <EmptyState title="No runs yet">
            <p>The daily scheduled build keeps these images current.</p>
          </EmptyState>
        ) : (
          <ul class="runs">
            {runs.map((run) => (
              <RunRow key={run.id} run={run} />
            ))}
          </ul>
        )}
      </section>

      <section class="card combo-section" aria-labelledby="names-title">
        <h2 id="names-title">Custom names</h2>
        {data.aliases.length === 0 && data.pending_aliases.length === 0 && (
          <p class="muted">This combination has no custom name. Request one from the request page with the same packages.</p>
        )}
        {data.aliases.length > 0 && (
          <ul class="aliases">
            {data.aliases.map((alias) => (
              <li key={alias}>
                <Chip tone="accent">Approved</Chip>
                <code class="alias-name">{alias}</code>
                {aliasRefs(alias).map((ref) => (
                  <span key={ref} class="muted">
                    {ref}
                  </span>
                ))}
              </li>
            ))}
          </ul>
        )}
        {data.pending_aliases.length > 0 && (
          <ul class="aliases">
            {data.pending_aliases.map((pending) => {
              const url = githubUrl(pending.pr_url);
              return (
                <li key={pending.name}>
                  <Chip tone="highlight">Awaiting approval</Chip>
                  <code class="alias-name">{pending.name}</code>
                  {url && <ExternalLink href={url}>Pull request</ExternalLink>}
                </li>
              );
            })}
          </ul>
        )}
      </section>
    </div>
  );
}

function Flag({ on }: { on: boolean }) {
  return (
    <span class="flag" data-on={on ? "" : undefined}>
      <Icon name={on ? "check" : "close"} size={14} />
      {on ? "Yes" : "No"}
    </span>
  );
}

export function Combo({ id }: { id: string }) {
  useDocumentTitle(`Combination ${id}`);
  const meta = dataOf(useResource(metaResource()));
  const [state, reload, restart] = useCombo(id);
  const delay =
    state.status === "ready"
      ? refreshDelay(state.data, state.idleSince === null ? 0 : Date.now() - state.idleSince)
      : null;
  useAutoRefresh(delay, reload, state);

  const heading = useRef<HTMLHeadingElement>(null);
  const previous = useRef(state.status);
  useEffect(() => {
    // The retry button leaves with the error; focus goes to the heading rather than the document.
    if (previous.current === "error" && state.status !== "error" && document.activeElement === document.body) {
      heading.current?.focus();
    }
    previous.current = state.status;
  }, [state.status]);

  // One heading for every state, so that focus on it survives loading.
  return (
    <div class="combo wrap">
      <header class="page-head combo-head">
        <p class="page-head__kicker">
          <Link href="/request">Combination images</Link>
        </p>
        <div class="combo-head__title">
          <h1 ref={heading} id="page-title" tabIndex={-1}>
            {state.status === "missing" ? "No combination" : "Combination"}{" "}
            <code class="combo-id combo-id--large">{id}</code>
          </h1>
          {state.status === "ready" && <CopyButton text={id} label="Copy the combination id" />}
        </div>
        {state.status === "ready" && <ComboIntro data={state.data} meta={meta} />}
        {state.status === "loading" && <Skeleton lines={5} label="Loading the combination" />}
        {state.status === "missing" && (
          <EmptyState
            title="Nothing has been requested with this id"
            action={
              <Link href="/request" class="btn btn--primary">
                Request a combination image
              </Link>
            }
          >
            <p>Check the link. The status page address is shown after a request is sent.</p>
          </EmptyState>
        )}
        {state.status === "error" && (
          <ErrorState title="The status did not load" error={state.error} onRetry={reload} />
        )}
      </header>
      {state.status === "ready" && (
        <ComboView
          data={state.data}
          meta={meta}
          refreshing={state.refreshing}
          refreshError={state.refreshError}
          delay={delay}
          onCheck={restart}
        />
      )}
    </div>
  );
}
