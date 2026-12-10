import { useEffect, useMemo, useRef, useState } from "preact/hooks";
import { ApiFailure, configResource, depsResource, indexResource, metaResource, postRequest } from "../api";
import { Notice } from "../components/Controls";
import { Icon } from "../components/Icon";
import { ErrorState } from "../components/States";
import { Turnstile } from "../components/Turnstile";
import { dataOf, useDocumentTitle, useNaming, usePrefersReducedMotion, useResource, type Async } from "../hooks";
import { checkAlias } from "../lib/alias";
import { plural } from "../lib/format";
import { BRANCH_ORDER, VARIANT_ORDER } from "../lib/labels";
import { DEFAULT_LIMITS } from "../lib/project";
import { dailyLimitMessage } from "../lib/quota";
import { requestsOpen } from "../lib/requests";
import {
  addPackage,
  hasPackage,
  loadSelection,
  planTargets,
  removePackage,
  saveSelection,
  setFlag,
  togglePackage,
  toggleValue,
  type Selection,
} from "../lib/selection";
import { mergeUnmet, summarizeInstall } from "../lib/summary";
import { navigate, type Location } from "../router";
import { nameLookup } from "../../../src/shared/closure";
import { comboId, isValidPackageName, normalize } from "../../../src/shared/spec";
import type { Branch, ComboRequestResponse, DepsIndex, MetaIndex, PackageIndex } from "../../../src/shared/types";
import { AliasInput, PackageList, Summary, TargetFields, type BranchInstall } from "./ContainerPanel";
import { RequestResult } from "./RequestResult";
import { RequestSearch } from "./RequestSearch";

function useSelection(): [Selection, (update: (current: Selection) => Selection) => void] {
  const [selection, setSelection] = useState<Selection>(loadSelection);
  useEffect(() => saveSelection(selection), [selection]);
  return [selection, setSelection];
}

/** Combo id of the selection; "unavailable" when the browser has no WebCrypto, as on plain http. */
function useComboId(selection: Selection): string | null | "unavailable" {
  const [id, setId] = useState<string | null | "unavailable">(null);
  const key = JSON.stringify(selection.packages);
  useEffect(() => {
    if (selection.packages.length === 0) {
      setId(null);
      return;
    }
    let current = true;
    comboId({ schema: 1, packages: selection.packages }).then(
      (value) => current && setId(value),
      () => current && setId("unavailable"),
    );
    return () => {
      current = false;
    };
  }, [key]);
  return id;
}

function useBranchData(branch: Branch, wanted: boolean, needDeps: boolean) {
  const index = useResource(wanted ? indexResource(branch) : null);
  const deps = useResource(wanted && needDeps ? depsResource(branch) : null);
  const indexData = dataOf(index);
  const lookup = useMemo(() => (indexData ? nameLookup(indexData) : null), [indexData]);
  return { index, deps, lookup };
}

/** Branch whose index the search uses: release unless only devel is chosen or published. */
function searchBranchFor(selection: Selection, meta: MetaIndex | null): Branch {
  if (meta && !meta.branches.release && meta.branches.devel) {
    return "devel";
  }
  return selection.branches.includes("devel") && !selection.branches.includes("release") ? "devel" : "release";
}

function installFor(
  branch: Branch,
  index: Async<PackageIndex>,
  deps: Async<DepsIndex>,
  lookup: ReadonlyMap<string, number> | null,
  selection: Selection,
): BranchInstall {
  if (selection.packages.length === 0) {
    return { branch, status: "ready", summary: { total: 0, unknown: [], unresolvable: [], unmet: new Map() } };
  }
  if (index.status === "error" || deps.status === "error") {
    return { branch, status: "error", message: "The package index did not load." };
  }
  if (index.status !== "ready" || deps.status !== "ready" || !lookup) {
    return { branch, status: "loading" };
  }
  try {
    return { branch, status: "ready", summary: summarizeInstall(index.data, deps.data, lookup, selection.packages) };
  } catch {
    return { branch, status: "error", message: "The dependency index is inconsistent." };
  }
}

/** Unmet dependencies of entries without dependencies, or null until every chosen branch is summarized. */
function unmetOf(installs: readonly BranchInstall[]): Map<string, string[]> | null {
  const ready = installs.flatMap((install) => (install.status === "ready" ? [install.summary] : []));
  return installs.length > 0 && ready.length === installs.length ? mergeUnmet(ready) : null;
}

function blockers(options: {
  enabled: boolean;
  packages: number;
  targets: number;
  aliasInvalid: boolean;
  installs: BranchInstall[];
  maxInstall: number;
  verified: boolean;
}): string[] {
  const reasons: string[] = [];
  if (!options.enabled) {
    reasons.push("Requests are closed at the moment.");
  }
  if (options.packages === 0) {
    reasons.push("Add at least one package.");
  }
  if (options.targets === 0) {
    reasons.push("Choose a branch and a base that has an image for it.");
  }
  if (options.aliasInvalid) {
    reasons.push("Fix the custom name or clear it.");
  }
  for (const install of options.installs) {
    if (install.status === "ready" && install.summary.unknown.length > 0) {
      reasons.push("Remove the packages that are not in every chosen branch.");
      break;
    }
  }
  if (options.installs.some((i) => i.status === "ready" && i.summary.total > options.maxInstall)) {
    reasons.push("Reduce the number of packages to install.");
  }
  if (options.enabled && !options.verified) {
    reasons.push("Complete the verification check.");
  }
  return reasons;
}

export function Request({ location }: { location: Location }) {
  useDocumentTitle("Request a combination image");
  const naming = useNaming();
  const reducedMotion = usePrefersReducedMotion();
  const configState = useResource(configResource());
  const config = dataOf(configState);
  const metaState = useResource(metaResource());
  const meta = dataOf(metaState);
  const limits = config?.limits ?? DEFAULT_LIMITS;
  const [selection, update] = useSelection();

  useEffect(() => {
    const add = new URLSearchParams(location.search).get("add");
    if (add !== null) {
      if (isValidPackageName(add)) {
        update((current) => addPackage(current, add, limits.max_selected));
      }
      navigate("/request", { replace: true });
    }
  }, [location.search]);

  const searchBranch = searchBranchFor(selection, meta);
  const needDeps = selection.packages.length > 0;
  const wanted = (branch: Branch) =>
    branch === searchBranch || (selection.branches.includes(branch) && (meta === null || meta.branches[branch] !== undefined));
  const release = useBranchData("release", wanted("release"), needDeps);
  const devel = useBranchData("devel", wanted("devel"), needDeps);
  const data = { release, devel };
  const searchData = data[searchBranch];

  const plan = planTargets(selection.branches, selection.variants, meta);
  const targetBranches = BRANCH_ORDER.filter((b) => plan.targets.some((t) => t.branch === b));
  const installs = targetBranches.map((b) => installFor(b, data[b].index, data[b].deps, data[b].lookup, selection));
  const id = useComboId(selection);
  const aliasField = checkAlias(selection.alias);

  const [token, setToken] = useState<string | null>(null);
  const [resetKey, setResetKey] = useState(0);
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<ApiFailure | null>(null);
  const [showReasons, setShowReasons] = useState(false);
  const [result, setResult] = useState<ComboRequestResponse | null>(null);
  const panel = useRef<HTMLElement>(null);
  const panelTitle = useRef<HTMLHeadingElement>(null);
  const focusPanel = useRef(false);
  const [panelInView, setPanelInView] = useState(false);

  useEffect(() => {
    if (result === null && focusPanel.current) {
      focusPanel.current = false;
      panelTitle.current?.focus();
    }
  }, [result]);

  useEffect(() => {
    const element = panel.current;
    if (!element || typeof IntersectionObserver !== "function") {
      return;
    }
    const observer = new IntersectionObserver(([entry]) => setPanelInView(entry?.isIntersecting ?? false), {
      threshold: 0.15,
    });
    observer.observe(element);
    return () => observer.disconnect();
  }, []);

  const enabled = config !== null && requestsOpen(config);
  const reasons = blockers({
    enabled,
    packages: selection.packages.length,
    targets: plan.targets.length,
    aliasInvalid: aliasField.status === "invalid",
    installs,
    maxInstall: limits.max_install,
    verified: token !== null,
  });

  const versionOfSelected = (name: string): string | null => {
    const lookup = searchData.lookup;
    const index = dataOf(searchData.index);
    const row = lookup?.get(name);
    return row === undefined ? null : (index?.packages[row]?.[1] ?? null);
  };

  const submit = async (event: Event) => {
    event.preventDefault();
    if (submitting) {
      return;
    }
    if (reasons.length > 0 || token === null) {
      setShowReasons(true);
      return;
    }
    setSubmitting(true);
    setSubmitError(null);
    // Turnstile tokens are single-use.
    setToken(null);
    try {
      const response = await postRequest({
        packages: normalize({ schema: 1, packages: selection.packages }).packages,
        targets: plan.targets,
        alias: aliasField.status === "valid" ? aliasField.alias : null,
        turnstile: token,
      });
      setResult(response);
      setShowReasons(false);
    } catch (error) {
      if (error instanceof ApiFailure && error.code === "daily_limit") {
        setSubmitError(new ApiFailure(error.status, dailyLimitMessage(), error.code));
      } else {
        setSubmitError(error instanceof ApiFailure ? error : new ApiFailure(0, "The request could not be sent."));
      }
    } finally {
      setSubmitting(false);
      setResetKey((n) => n + 1);
    }
  };

  const edit = () => {
    focusPanel.current = true;
    setToken(null);
    setResult(null);
  };

  const scrollToPanel = () =>
    panel.current?.scrollIntoView({ behavior: reducedMotion ? "auto" : "smooth", block: "start" });

  const indexError = searchData.index.status === "error" ? searchData.index.error : null;

  return (
    <div class="request wrap">
      <header class="page-head">
        <h1 id="page-title" tabIndex={-1}>
          Request a combination image
        </h1>
        <p>
          Choose packages from Bioconductor and CRAN. Each branch and base you tick becomes one image, rebuilt whenever
          one of its packages changes.
        </p>
      </header>

      <div class="request__layout">
        <RequestSearch
          index={dataOf(searchData.index)}
          error={indexError}
          onRetry={searchData.index.retry}
          isSelected={(name) => hasPackage(selection, name)}
          onToggle={(name) => update((current) => togglePackage(current, name, limits.max_selected))}
          full={selection.packages.length >= limits.max_selected}
        />

        <aside ref={panel} class="panel" aria-labelledby="panel-title" id="your-container">
          {result ? (
            <RequestResult result={result} meta={meta} onEdit={edit} />
          ) : (
            <form class="panel__form" onSubmit={submit} noValidate>
              <div class="panel__head">
                <h2 ref={panelTitle} id="panel-title" tabIndex={-1}>
                  Your container
                </h2>
                <span class="panel__count">{plural(selection.packages.length, "package", "packages")}</span>
              </div>

              <PackageList
                packages={selection.packages}
                versions={versionOfSelected}
                unmet={unmetOf(installs)}
                onFlag={(name, flag, value) => update((current) => setFlag(current, name, flag, value))}
                onRemove={(name) => update((current) => removePackage(current, name))}
                onClear={() => update((current) => ({ ...current, packages: [] }))}
              />

              <TargetFields
                selection={selection}
                meta={meta}
                onBranch={(branch, on) =>
                  update((current) => ({ ...current, branches: toggleValue(current.branches, branch, on, BRANCH_ORDER) }))
                }
                onVariant={(variant, on) =>
                  update((current) => ({ ...current, variants: toggleValue(current.variants, variant, on, VARIANT_ORDER) }))
                }
              />

              <AliasInput
                value={selection.alias}
                field={aliasField}
                targets={plan.targets}
                naming={naming}
                onChange={(alias) => update((current) => ({ ...current, alias }))}
              />

              <Summary
                count={selection.packages.length}
                installs={installs}
                id={id}
                targets={plan.targets}
                unavailable={plan.unavailable}
                meta={meta}
                naming={naming}
                maxInstall={limits.max_install}
              />

              {configState.status === "error" && (
                <ErrorState
                  title="The request service did not respond"
                  error={configState.error}
                  onRetry={configState.retry}
                />
              )}
              {metaState.status === "error" && (
                <ErrorState title="The branch list did not load" error={metaState.error} onRetry={metaState.retry} />
              )}
              {config && !enabled && (
                <Notice tone="info">
                  Requests are closed at the moment. The package counts and image names above are still exact.
                </Notice>
              )}

              {enabled && config && (
                <Turnstile sitekey={config.turnstile_sitekey} onToken={setToken} resetKey={resetKey} />
              )}

              {submitError && (
                <div class="submit-error" role="alert">
                  <Icon name="alert" size={18} />
                  <p>{submitError.message}</p>
                </div>
              )}

              {showReasons && reasons.length > 0 && (
                <ul class="reasons" role="alert" id="submit-reasons">
                  {reasons.map((reason) => (
                    <li key={reason}>{reason}</li>
                  ))}
                </ul>
              )}

              <button
                type="submit"
                class="btn btn--primary btn--block btn--large"
                aria-disabled={submitting || reasons.length > 0}
                aria-describedby={showReasons && reasons.length > 0 ? "submit-reasons" : undefined}
                data-loading={submitting ? "" : undefined}
              >
                {submitting ? (
                  <>
                    <span class="spinner" aria-hidden="true" />
                    Requesting image
                  </>
                ) : (
                  "Request image"
                )}
              </button>
            </form>
          )}
        </aside>
      </div>

      {!result && !panelInView && selection.packages.length > 0 && (
        <div class="mobile-bar">
          <span>{plural(selection.packages.length, "package", "packages")} selected</span>
          <button type="button" class="btn btn--primary btn--small" onClick={scrollToPanel}>
            Review
          </button>
        </div>
      )}
    </div>
  );
}
