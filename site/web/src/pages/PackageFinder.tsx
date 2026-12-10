import { useEffect, useMemo, useState } from "preact/hooks";
import type { TargetedKeyboardEvent } from "preact";
import { indexResource, metaResource } from "../api";
import { Chip, Notice, RepoBadge } from "../components/Controls";
import { Icon } from "../components/Icon";
import { ErrorState, Skeleton } from "../components/States";
import { PublishedImage } from "../components/PublishedImage";
import { dataOf, useNaming, useResource } from "../hooks";
import { buildCatalogue, finderBranches, imageTargets, type Catalogue } from "../lib/finder";
import { formatCount, orList } from "../lib/format";
import { BRANCH_ORDER, targetLabel, versionOf } from "../lib/labels";
import { imageRefs } from "../lib/naming";
import { search } from "../lib/search";
import { Link } from "../router";
import { FLAG_DEPRECATED, FLAG_UNRESOLVABLE, type Branch, type MetaIndex, type Target } from "../../../src/shared/types";

const SHOWN = 8;
const EXAMPLES = ["DESeq2", "limma", "SingleCellExperiment", "edgeR"];

/** A package with the target of its first per-package image. */
export interface PackageImage {
  name: string;
  target: Target;
}

function PackageImages({ catalogue, row, meta }: { catalogue: Catalogue; row: number; meta: MetaIndex | null }) {
  const naming = useNaming();
  const pkg = catalogue.packages[row];
  if (!pkg) {
    return null;
  }
  const { name } = pkg;
  const { version, repo, title, flags } = pkg.primary;
  const targets = imageTargets(pkg, meta);
  const versionFor = (branch: Branch) => versionOf(meta, branch) ?? catalogue.versions[branch] ?? null;

  return (
    <div class="finder__detail">
      <div class="finder__detail-head">
        <h3 class="finder__name">{name}</h3>
        <span class="finder__version">{version}</span>
        <RepoBadge repo={repo} />
        {(flags & FLAG_DEPRECATED) !== 0 && <Chip tone="highlight">Deprecated</Chip>}
      </div>
      <p class="finder__title">{title}</p>
      {(flags & FLAG_UNRESOLVABLE) !== 0 && (
        <Notice tone="danger">A required dependency of {name} is missing from the repositories, so its image may not build.</Notice>
      )}
      {targets.length > 0 ? (
        <div class="finder__images">
          {targets.map((target) => (
            <PublishedImage
              key={`${name}/${target.branch}/${target.variant}`}
              label={targetLabel(target, meta)}
              refs={imageRefs(naming, "package", target.variant, name, target.branch, versionFor(target.branch))}
            />
          ))}
        </div>
      ) : (
        <div class="finder__no-image">
          <p>
            Per-package images cover Bioconductor software packages. {name} can go into a combination image with any
            other packages you need.
          </p>
          <Link class="btn btn--secondary btn--small" href={`/request?add=${encodeURIComponent(name)}`}>
            <Icon name="plus" size={16} />
            Request an image with {name}
          </Link>
        </div>
      )}
    </div>
  );
}

function searchedIn(catalogue: Catalogue): string {
  const bioc = BRANCH_ORDER.flatMap((branch) => {
    const version = catalogue.versions[branch];
    return version === undefined ? [] : [`Bioconductor ${version}`];
  });
  return orList([...bioc, "CRAN"]);
}

/** Live search over the package indexes of every branch that shows the images of the chosen package. */
export function PackageFinder({ onChoose }: { onChoose: (image: PackageImage | null) => void }) {
  const [wanted, setWanted] = useState(false);
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(0);
  const [chosen, setChosen] = useState<number | null>(null);
  const metaState = useResource(metaResource());
  const meta = dataOf(metaState);
  const branches = finderBranches(meta);
  const load = (branch: Branch) => (wanted && branches.includes(branch) ? indexResource(branch) : null);
  const indexStates = { release: useResource(load("release")), devel: useResource(load("devel")) };
  const needed = branches.map((branch) => indexStates[branch]);
  const failed = needed.find((state) => state.status === "error");
  const indexes = needed.flatMap((state) => (state.status === "ready" ? [state.data] : []));
  const complete = metaState.status !== "loading" && indexes.length === needed.length;
  const releaseIndex = dataOf(indexStates.release);
  const develIndex = dataOf(indexStates.devel);
  const catalogue = useMemo(
    () => (complete ? buildCatalogue(indexes) : null),
    [complete, releaseIndex, develIndex],
  );
  const result = useMemo(
    () => (catalogue ? search(catalogue.search, query, { limit: SHOWN }) : { indices: [], total: 0 }),
    [catalogue, query],
  );

  useEffect(() => {
    const pkg = chosen !== null ? catalogue?.packages[chosen] : undefined;
    const target = pkg ? imageTargets(pkg, meta)[0] : undefined;
    onChoose(pkg && target ? { name: pkg.name, target } : null);
  }, [chosen, catalogue, meta]);

  const choose = (row: number | undefined) => {
    if (row !== undefined) {
      setChosen(row);
    }
  };

  const updateQuery = (value: string) => {
    setWanted(true);
    setQuery(value);
    setActive(0);
    setChosen(null);
  };

  const onKeyDown = (event: TargetedKeyboardEvent<HTMLInputElement>) => {
    const count = result.indices.length;
    if (event.key === "ArrowDown" && count > 0) {
      event.preventDefault();
      setChosen(null);
      setActive((i) => (i + 1) % count);
    } else if (event.key === "ArrowUp" && count > 0) {
      event.preventDefault();
      setChosen(null);
      setActive((i) => (i - 1 + count) % count);
    } else if (event.key === "Enter") {
      event.preventDefault();
      choose(result.indices[active]);
    } else if (event.key === "Escape") {
      updateQuery("");
    }
  };

  const listOpen = chosen === null && result.indices.length > 0;
  const chosenName = chosen !== null ? catalogue?.packages[chosen]?.name : undefined;
  let status = "";
  if (chosenName) {
    status = `Showing images for ${chosenName}`;
  } else if (catalogue && query.trim() !== "") {
    status = result.total === 0 ? "No matching packages" : `${formatCount(result.total)} matching packages`;
  }
  const activeId = listOpen ? `finder-option-${active}` : undefined;

  let body;
  if (failed?.status === "error") {
    body = <ErrorState title="The package index did not load" error={failed.error} onRetry={failed.retry} />;
  } else if (query.trim() === "") {
    body = (
      <div class="finder__hint">
        <p>Try a package name or a word from its title.</p>
        <div class="finder__examples">
          {EXAMPLES.map((name) => (
            <button key={name} type="button" class="example" onClick={() => updateQuery(name)}>
              {name}
            </button>
          ))}
        </div>
      </div>
    );
  } else if (!catalogue) {
    body = <Skeleton lines={4} label="Loading the package index" />;
  } else if (chosen !== null) {
    body = (
      <>
        <button type="button" class="finder__back" onClick={() => setChosen(null)}>
          <Icon name="back" size={16} />
          All results for “{query.trim()}”
        </button>
        <PackageImages catalogue={catalogue} row={chosen} meta={meta} />
      </>
    );
  } else if (result.total === 0) {
    body = (
      <div class="finder__hint">
        <p>
          No package matches “{query.trim()}” in {searchedIn(catalogue)}. Check the spelling, or search for a word
          from the title.
        </p>
      </div>
    );
  } else {
    body = null;
  }

  return (
    <div class="finder">
      <label class="finder__label" for="finder-input">
        Find a package image
      </label>
      <div class="search-field">
        <Icon name="search" size={18} />
        <input
          id="finder-input"
          type="text"
          role="combobox"
          enterKeyHint="search"
          autocomplete="off"
          spellcheck={false}
          placeholder="Package name, such as DESeq2"
          aria-expanded={listOpen}
          aria-controls="finder-results"
          aria-activedescendant={activeId}
          aria-autocomplete="list"
          value={query}
          onFocus={() => setWanted(true)}
          onInput={(event) => updateQuery(event.currentTarget.value)}
          onKeyDown={onKeyDown}
        />
      </div>
      <ul id="finder-results" class="finder__results" role="listbox" aria-label="Matching packages" hidden={!listOpen}>
        {listOpen &&
          catalogue &&
          result.indices.map((row, i) => {
            const pkg = catalogue.packages[row];
            if (!pkg) {
              return null;
            }
            return (
              <li
                key={row}
                id={`finder-option-${i}`}
                role="option"
                aria-selected={i === active}
                class="finder__option"
                onMouseDown={(event) => event.preventDefault()}
                onClick={() => choose(row)}
              >
                <span class="finder__option-name">{pkg.name}</span>
                <span class="finder__option-title">{pkg.primary.title}</span>
                <RepoBadge repo={pkg.primary.repo} />
              </li>
            );
          })}
      </ul>
      {listOpen && result.total > SHOWN && (
        <p class="finder__more">
          {formatCount(result.total - SHOWN)} more {result.total - SHOWN === 1 ? "match" : "matches"}. Keep typing to narrow
          the list.
        </p>
      )}
      <p class="visually-hidden" role="status">
        {status}
      </p>
      <div class="finder__body">{body}</div>
    </div>
  );
}
