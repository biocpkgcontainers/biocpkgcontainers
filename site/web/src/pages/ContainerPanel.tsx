import { Fragment, type ComponentChildren } from "preact";
import { Notice, Switch } from "../components/Controls";
import { Icon } from "../components/Icon";
import { Skeleton } from "../components/States";
import { TargetImage } from "../components/TargetImage";
import type { AliasField } from "../lib/alias";
import { formatCount, plural } from "../lib/format";
import { branchLabel, BRANCH_ORDER, displayOrder, targetLabel, VARIANT_ORDER, variantLabel, versionOf } from "../lib/labels";
import { imageRefs } from "../lib/naming";
import type { Naming } from "../lib/project";
import type { Selection } from "../lib/selection";
import { unmetWarning, type InstallSummary } from "../lib/summary";
import type { Branch, MetaIndex, SpecEntry, Target, Variant } from "../../../src/shared/types";

export type BranchInstall =
  | { branch: Branch; status: "loading" }
  | { branch: Branch; status: "error"; message: string }
  | { branch: Branch; status: "ready"; summary: InstallSummary };

function PackageItem({
  entry,
  version,
  unmet,
  onFlag,
  onRemove,
}: {
  entry: SpecEntry;
  version: string | null;
  unmet: ReadonlyMap<string, readonly string[]> | null;
  onFlag: (flag: "deps" | "suggests", value: boolean) => void;
  onRemove: () => void;
}) {
  const warningId = `deps-warning-${entry.name}`;
  const warning = entry.deps ? null : unmetWarning(unmet === null ? null : (unmet.get(entry.name) ?? []));
  return (
    <li class="pkg">
      <div class="pkg__head">
        <span class="pkg__name">{entry.name}</span>
        {version && <span class="pkg__version">{version}</span>}
        <button type="button" class="icon-btn pkg__remove" onClick={onRemove} aria-label={`Remove ${entry.name}`}>
          <Icon name="close" size={16} />
        </button>
      </div>
      <div class="pkg__switches">
        <Switch
          label="Dependencies"
          name={`Dependencies for ${entry.name}`}
          checked={entry.deps}
          onChange={(value) => onFlag("deps", value)}
          describedBy={warning === null ? undefined : warningId}
        />
        <Switch
          label="Suggests"
          name={`Suggests for ${entry.name}`}
          checked={entry.suggests}
          onChange={(value) => onFlag("suggests", value)}
        />
      </div>
      {warning !== null && <Notice id={warningId}>{warning}</Notice>}
    </li>
  );
}

function Field({ legend, children, note, noteId }: { legend: string; children: ComponentChildren; note?: ComponentChildren; noteId?: string }) {
  return (
    <fieldset class="field">
      <legend class="field__legend">{legend}</legend>
      <div class="field__options">{children}</div>
      {note && (
        <p class="field__note" id={noteId}>
          {note}
        </p>
      )}
    </fieldset>
  );
}

function Checkbox({
  label,
  checked,
  disabled,
  onChange,
  title,
  describedBy,
}: {
  label: string;
  checked: boolean;
  disabled?: boolean;
  onChange: (checked: boolean) => void;
  title?: string;
  describedBy?: string;
}) {
  return (
    <label class="check" title={title} data-disabled={disabled ? "" : undefined}>
      <input
        type="checkbox"
        checked={checked}
        disabled={disabled}
        aria-describedby={describedBy}
        onChange={(event) => onChange(event.currentTarget.checked)}
      />
      <span class="check__box" aria-hidden="true">
        <Icon name="check" size={14} />
      </span>
      <span>{label}</span>
    </label>
  );
}

export function PackageList({
  packages,
  versions,
  unmet,
  onFlag,
  onRemove,
  onClear,
}: {
  packages: readonly SpecEntry[];
  versions: (name: string) => string | null;
  /** Unmet dependencies of entries without dependencies; null while they are not known. */
  unmet: ReadonlyMap<string, readonly string[]> | null;
  onFlag: (name: string, flag: "deps" | "suggests", value: boolean) => void;
  onRemove: (name: string) => void;
  onClear: () => void;
}) {
  if (packages.length === 0) {
    return (
      <div class="panel-empty">
        <p class="panel-empty__title">No packages yet</p>
        <p>Search for packages and press Enter or click a result to add it here.</p>
      </div>
    );
  }
  return (
    <>
      <ul class="pkgs" aria-label="Selected packages">
        {packages.map((entry) => (
          <PackageItem
            key={entry.name}
            entry={entry}
            version={versions(entry.name)}
            unmet={unmet}
            onFlag={(flag, value) => onFlag(entry.name, flag, value)}
            onRemove={() => onRemove(entry.name)}
          />
        ))}
      </ul>
      <button type="button" class="link-btn" onClick={onClear}>
        Remove all packages
      </button>
    </>
  );
}

export function TargetFields({
  selection,
  meta,
  onBranch,
  onVariant,
}: {
  selection: Selection;
  meta: MetaIndex | null;
  onBranch: (branch: Branch, on: boolean) => void;
  onVariant: (variant: Variant, on: boolean) => void;
}) {
  const releaseVersion = versionOf(meta, "release");
  const bioc2uBranches = BRANCH_ORDER.filter((b) => meta?.branches[b]?.bioc2u);
  const bioc2uUsable = meta === null || selection.branches.some((b) => bioc2uBranches.includes(b));
  let bioc2uNote: string | undefined;
  if (meta !== null && bioc2uBranches.length === 0) {
    bioc2uNote = "No bioc2u base is published for the current branches.";
  } else if (meta !== null && bioc2uBranches.length < BRANCH_ORDER.length) {
    const names = bioc2uBranches.map((b) => branchLabel(b, versionOf(meta, b))).join(" and ");
    bioc2uNote = `bioc2u images exist for ${names} only.`;
  }

  return (
    <div class="fields">
      <Field legend="Branches">
        {BRANCH_ORDER.map((branch) => {
          const available = meta === null || meta.branches[branch] !== undefined;
          return (
            <Checkbox
              key={branch}
              label={branchLabel(branch, versionOf(meta, branch))}
              checked={selection.branches.includes(branch)}
              disabled={!available}
              title={available ? undefined : "This branch has no package index yet."}
              onChange={(on) => onBranch(branch, on)}
            />
          );
        })}
      </Field>
      <Field legend="Bases" note={bioc2uNote} noteId={bioc2uNote ? "bioc2u-note" : undefined}>
        {VARIANT_ORDER.map((variant) => {
          const disabled = variant === "bioc2u" && !bioc2uUsable;
          return (
            <Checkbox
              key={variant}
              label={variantLabel(variant)}
              checked={selection.variants.includes(variant) && !disabled}
              disabled={disabled}
              title={variant === "bioc2u" ? bioc2uNote : undefined}
              describedBy={variant === "bioc2u" && bioc2uNote ? "bioc2u-note" : undefined}
              onChange={(on) => onVariant(variant, on)}
            />
          );
        })}
      </Field>
      {releaseVersion === null && meta !== null && (
        <Notice>The release index is not published yet, so release images cannot be requested.</Notice>
      )}
    </div>
  );
}

export function AliasInput({
  value,
  field,
  targets,
  naming,
  onChange,
}: {
  value: string;
  field: AliasField;
  /** The chosen targets, whose images the preview names. */
  targets: readonly Target[];
  naming: Naming;
  onChange: (value: string) => void;
}) {
  const invalid = field.status === "invalid";
  const preview =
    field.status === "valid"
      ? displayOrder(targets).flatMap((target) =>
          imageRefs(naming, "combo", target.variant, field.alias, target.branch, null).slice(0, 1),
        )
      : [];
  return (
    <div class="field alias">
      <label class="field__legend" for="alias-input">
        Custom name <span class="field__optional">optional</span>
      </label>
      <input
        id="alias-input"
        class="input"
        type="text"
        inputMode="text"
        autocomplete="off"
        autocapitalize="none"
        spellcheck={false}
        maxLength={64}
        placeholder="for example, rnaseq-tools"
        value={value}
        aria-invalid={invalid}
        aria-describedby="alias-help alias-message"
        onInput={(event) => onChange(event.currentTarget.value)}
      />
      <p id="alias-message" class="alias__message" data-status={field.status} aria-live="polite">
        {field.status === "invalid" && (
          <>
            <Icon name="alert" size={14} />
            <span>{field.message}</span>
          </>
        )}
        {field.status === "valid" && preview.length > 0 && (
          <>
            <Icon name="check" size={14} />
            <span>
              After approval, also published as{" "}
              {preview.map((ref, i) => (
                <Fragment key={ref}>
                  {i > 0 && (i === preview.length - 1 ? " and " : ", ")}
                  <code>{ref}</code>
                </Fragment>
              ))}
            </span>
          </>
        )}
      </p>
      <p id="alias-help" class="field__note">
        The image is published under its combination id as soon as it builds. A custom name is added after a
        maintainer approves it.
      </p>
    </div>
  );
}

export function Summary({
  count,
  installs,
  id,
  targets,
  unavailable,
  meta,
  naming,
  maxInstall,
}: {
  count: number;
  installs: BranchInstall[];
  id: string | null | "unavailable";
  targets: Target[];
  unavailable: Target[];
  meta: MetaIndex | null;
  naming: Naming;
  maxInstall: number;
}) {
  const ready = installs.flatMap((i) => (i.status === "ready" ? [i] : []));
  const spoken = [
    plural(count, "package selected", "packages selected"),
    ...ready.map((i) => `${branchLabel(i.branch)}: ${plural(i.summary.total, "package", "packages")} to install`),
  ].join(". ");

  return (
    <div class="summary">
      <p class="visually-hidden" aria-live="polite">
        {spoken}
      </p>
      <dl class="summary__facts">
        <div class="fact">
          <dt>Selected</dt>
          <dd>{plural(count, "package", "packages")}</dd>
        </div>
        {installs.map((install) => (
          <div class="fact" key={install.branch}>
            <dt>To install on {branchLabel(install.branch, versionOf(meta, install.branch))}</dt>
            <dd>
              {install.status === "loading" && <Skeleton lines={1} label="Computing the package count" />}
              {install.status === "error" && <span class="fact__error">{install.message}</span>}
              {install.status === "ready" && plural(install.summary.total, "package", "packages")}
            </dd>
          </div>
        ))}
        <div class="fact fact--wide">
          <dt>Combination id</dt>
          <dd>
            {id === null && <span class="fact__muted">Add a package to see it</span>}
            {id === "unavailable" && <span class="fact__muted">Shown after the request is sent</span>}
            {id !== null && id !== "unavailable" && <code class="combo-id">{id}</code>}
          </dd>
        </div>
      </dl>

      {ready.map(({ branch, summary }) => {
        const label = branchLabel(branch, versionOf(meta, branch));
        return (
          <div key={branch} class="summary__warnings">
            {summary.unknown.length > 0 && (
              <Notice tone="danger">
                Not in {label}: {summary.unknown.join(", ")}. Remove {summary.unknown.length === 1 ? "it" : "them"} or
                untick {label}.
              </Notice>
            )}
            {summary.total > maxInstall && (
              <Notice tone="danger">
                {label} needs {formatCount(summary.total)} packages, over the limit of {formatCount(maxInstall)}. Turn off
                Suggests on some packages.
              </Notice>
            )}
            {summary.unresolvable.length > 0 && (
              <Notice>
                On {label}, {summary.unresolvable.slice(0, 5).join(", ")}
                {summary.unresolvable.length > 5 ? ` and ${summary.unresolvable.length - 5} more` : ""}{" "}
                {summary.unresolvable.length === 1 ? "has" : "have"} a dependency missing from the repositories; the build
                may fail.
              </Notice>
            )}
          </div>
        );
      })}

      {unavailable.length > 0 && (
        <p class="field__note">
          Skipped: {unavailable.map((t) => targetLabel(t, meta)).join("; ")}. No base image exists for{" "}
          {unavailable.length === 1 ? "it" : "them"}.
        </p>
      )}

      {id !== null && id !== "unavailable" && targets.length > 0 && (
        <div class="summary__images">
          <p class="summary__heading">Images</p>
          {displayOrder(targets).map((target) => (
            <TargetImage
              key={`${target.branch}/${target.variant}`}
              label={targetLabel(target, meta)}
              refs={imageRefs(naming, "combo", target.variant, id, target.branch, versionOf(meta, target.branch))}
            />
          ))}
        </div>
      )}
    </div>
  );
}
