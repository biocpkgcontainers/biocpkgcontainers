import type { TargetedKeyboardEvent } from "preact";
import { useEffect, useMemo, useRef, useState } from "preact/hooks";
import type { ApiFailure } from "../api";
import { Chip, Notice, RepoBadge } from "../components/Controls";
import { Icon } from "../components/Icon";
import { EmptyState, ErrorState, Skeleton } from "../components/States";
import { formatCount } from "../lib/format";
import { buildSearchIndex, search, type SourceFilter } from "../lib/search";
import { FLAG_DEPRECATED, FLAG_UNRESOLVABLE, type PackageIndex } from "../../../src/shared/types";

const LIMIT = 50;
const FILTERS: { value: SourceFilter; label: string }[] = [
  { value: "all", label: "All" },
  { value: "bioconductor", label: "Bioconductor" },
  { value: "cran", label: "CRAN" },
];

export function RequestSearch({
  index,
  error,
  onRetry,
  isSelected,
  onToggle,
  full,
}: {
  index: PackageIndex | null;
  error: ApiFailure | null;
  onRetry: () => void;
  isSelected: (name: string) => boolean;
  onToggle: (name: string) => void;
  full: boolean;
}) {
  const [query, setQuery] = useState("");
  const [source, setSource] = useState<SourceFilter>("all");
  const [active, setActive] = useState(0);
  const list = useRef<HTMLUListElement>(null);
  const searchIndex = useMemo(() => (index ? buildSearchIndex(index) : null), [index]);
  const result = useMemo(
    () => (searchIndex ? search(searchIndex, query, { source, limit: LIMIT }) : { indices: [], total: 0 }),
    [searchIndex, query, source],
  );
  const count = result.indices.length;

  useEffect(() => setActive(0), [query, source]);

  useEffect(() => {
    list.current?.querySelector<HTMLElement>(`#request-option-${active}`)?.scrollIntoView({ block: "nearest" });
  }, [active]);

  const toggleRow = (row: number | undefined) => {
    const name = row === undefined ? undefined : index?.packages[row]?.[0];
    if (name !== undefined) {
      onToggle(name);
    }
  };

  const onKeyDown = (event: TargetedKeyboardEvent<HTMLInputElement>) => {
    if (event.key === "ArrowDown" && count > 0) {
      event.preventDefault();
      setActive((i) => Math.min(i + 1, count - 1));
    } else if (event.key === "ArrowUp" && count > 0) {
      event.preventDefault();
      setActive((i) => Math.max(i - 1, 0));
    } else if (event.key === "Home" && event.ctrlKey && count > 0) {
      setActive(0);
    } else if (event.key === "End" && event.ctrlKey && count > 0) {
      setActive(count - 1);
    } else if (event.key === "Enter") {
      event.preventDefault();
      toggleRow(result.indices[active]);
    } else if (event.key === "Escape" && query !== "") {
      event.preventDefault();
      setQuery("");
    }
  };

  const trimmed = query.trim();
  let status = "";
  if (index && trimmed !== "") {
    status =
      result.total === 0
        ? "No matching packages"
        : result.total > LIMIT
          ? `Showing ${LIMIT} of ${formatCount(result.total)} matches`
          : `${formatCount(result.total)} ${result.total === 1 ? "match" : "matches"}`;
  }

  let body;
  if (error) {
    body = <ErrorState title="The package index did not load" error={error} onRetry={onRetry} />;
  } else if (!index) {
    body = <Skeleton lines={6} label="Loading the package index" />;
  } else if (trimmed === "") {
    body = (
      <EmptyState title={`Search ${formatCount(index.packages.length)} packages`}>
        <p>
          Bioconductor {index.bioc_version} and CRAN, by name or by a word from the title. Use the arrow keys to move
          through results and Enter to add or remove a package.
        </p>
      </EmptyState>
    );
  } else if (result.total === 0) {
    body = (
      <EmptyState title={`Nothing matches “${trimmed}”`}>
        <p>
          {source === "all"
            ? "Check the spelling, or try a word from the package title."
            : `Only ${source === "cran" ? "CRAN" : "Bioconductor"} packages are shown. Switch the source to All to search everything.`}
        </p>
      </EmptyState>
    );
  } else {
    body = (
      <>
        <ul
          ref={list}
          id="request-results"
          class="results"
          role="listbox"
          aria-label="Packages"
          aria-multiselectable="true"
        >
          {result.indices.map((row, i) => {
            const entry = index.packages[row];
            if (!entry) {
              return null;
            }
            const [name, version, repoIdx, title, flags] = entry;
            const selected = isSelected(name);
            return (
              <li
                key={row}
                id={`request-option-${i}`}
                role="option"
                aria-selected={selected}
                aria-disabled={!selected && full}
                class={i === active ? "result is-active" : "result"}
                onMouseDown={(event) => event.preventDefault()}
                onClick={() => {
                  setActive(i);
                  toggleRow(row);
                }}
              >
                <span class="result__check" aria-hidden="true">
                  <Icon name={selected ? "check" : "plus"} size={16} />
                </span>
                <span class="result__main">
                  <span class="result__line">
                    <span class="result__name">{name}</span>
                    <span class="result__version">{version}</span>
                    <RepoBadge repo={index.repos[repoIdx]} />
                    {(flags & FLAG_DEPRECATED) !== 0 && <Chip tone="highlight">Deprecated</Chip>}
                    {(flags & FLAG_UNRESOLVABLE) !== 0 && <Chip tone="danger">Missing dependency</Chip>}
                  </span>
                  <span class="result__title">{title}</span>
                </span>
              </li>
            );
          })}
        </ul>
        {result.total > LIMIT && (
          <p class="results__more">
            {formatCount(result.total - LIMIT)} more not shown. Refine your search to see them.
          </p>
        )}
      </>
    );
  }

  return (
    <section class="picker" aria-labelledby="picker-title">
      <h2 id="picker-title" class="picker__title">
        Packages
      </h2>
      <div class="search-field search-field--large">
        <Icon name="search" size={20} />
        <input
          type="text"
          role="combobox"
          enterKeyHint="search"
          autocomplete="off"
          spellcheck={false}
          aria-label="Search packages"
          placeholder="Search by name or title"
          aria-controls="request-results"
          aria-expanded={count > 0}
          aria-activedescendant={count > 0 ? `request-option-${active}` : undefined}
          aria-autocomplete="list"
          value={query}
          onInput={(event) => setQuery(event.currentTarget.value)}
          onKeyDown={onKeyDown}
        />
      </div>
      <div class="picker__bar">
        <fieldset class="filters">
          <legend class="visually-hidden">Source</legend>
          {FILTERS.map((filter) => (
            <label key={filter.value} class="filter">
              <input
                type="radio"
                name="source"
                value={filter.value}
                checked={source === filter.value}
                onChange={() => setSource(filter.value)}
              />
              <span>{filter.label}</span>
            </label>
          ))}
        </fieldset>
        <p class="picker__status" role="status">
          {status}
        </p>
      </div>
      {full && (
        <Notice>The selection is full. Remove a package to add another.</Notice>
      )}
      {body}
    </section>
  );
}
