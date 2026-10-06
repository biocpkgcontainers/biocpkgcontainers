import { useEffect, useRef } from "preact/hooks";
import { ExternalLink, Notice } from "../components/Controls";
import { Icon } from "../components/Icon";
import { TargetImage } from "../components/TargetImage";
import { displayOrder, targetLabel } from "../lib/labels";
import { requestOutcome } from "../lib/runs";
import { githubUrl } from "../lib/urls";
import { Link } from "../router";
import { isComboId } from "../../../src/shared/spec";
import type { ComboRequestResponse, MetaIndex } from "../../../src/shared/types";

function BuildLine({ result }: { result: ComboRequestResponse }) {
  const runUrl = githubUrl(result.build.run_url);
  const outcome = requestOutcome(result);
  if (outcome === "dispatch_failed") {
    return (
      <Notice>
        The request is saved, but its build could not be started now. The daily scheduled build picks it up.
      </Notice>
    );
  }
  if (outcome === "up_to_date") {
    return (
      <p>
        Every requested image was already part of this combination, so no build was started. The status page shows
        which of them are published.
      </p>
    );
  }
  return (
    <p>
      A build has started. The status page shows each image once it is published.{" "}
      {runUrl && <ExternalLink href={runUrl}>Follow the build on GitHub</ExternalLink>}
    </p>
  );
}

function headingOf(result: ComboRequestResponse): string {
  if (result.created) {
    return "Combination requested";
  }
  return requestOutcome(result) === "up_to_date" ? "Already requested" : "Images added";
}

export function RequestResult({
  result,
  meta,
  onEdit,
}: {
  result: ComboRequestResponse;
  meta: MetaIndex | null;
  onEdit: () => void;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => heading.current?.focus(), []);
  const statusPath = isComboId(result.id) ? `/c/${result.id}` : null;
  const prUrl = githubUrl(result.alias?.pr_url);

  return (
    <div class="result-view">
      <div class="result-view__head">
        <span class="result-view__icon" aria-hidden="true">
          <Icon name="check" size={20} />
        </span>
        <div>
          <h2 ref={heading} tabIndex={-1} class="result-view__title">
            {headingOf(result)}
          </h2>
          <p class="result-view__id">
            Combination id <code class="combo-id">{result.id}</code>
          </p>
        </div>
      </div>

      <BuildLine result={result} />

      <div class="summary__images">
        <p class="summary__heading">Images</p>
        {displayOrder(result.images).map((image) => (
          <TargetImage key={`${image.branch}/${image.variant}`} label={targetLabel(image, meta)} refs={image.refs} />
        ))}
      </div>

      {result.alias && result.alias.state === "approved" && (
        <Notice tone="info">
          The custom name <code>{result.alias.name}</code> is approved for this combination; its images are published
          under that name as well.
        </Notice>
      )}
      {result.alias && result.alias.state === "pending" && (
        <Notice tone="info">
          The custom name <code>{result.alias.name}</code> waits for a maintainer to approve it.{" "}
          {prUrl && <ExternalLink href={prUrl}>See the pull request</ExternalLink>}
        </Notice>
      )}

      <div class="result-view__actions">
        {statusPath && (
          <Link href={statusPath} class="btn btn--primary">
            Open the status page
          </Link>
        )}
        <button type="button" class="btn btn--secondary" onClick={onEdit}>
          Change the selection
        </button>
      </div>
    </div>
  );
}
