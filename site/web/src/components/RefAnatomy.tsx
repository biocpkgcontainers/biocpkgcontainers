import { splitRef } from "../lib/naming";

/** An image reference split into the parts a reader needs to build one by hand. */
export function RefAnatomy({ imageRef, caption }: { imageRef: string; caption: string }) {
  const parts = splitRef(imageRef);
  if (!parts) {
    return null;
  }
  const segments = [
    { text: `${parts.registry}/`, label: "Registry and owner", key: "registry" },
    { text: parts.repository, label: "Repository, named after the package", key: "repository" },
    { text: `:${parts.tag}`, label: "Tag, the Bioconductor branch", key: "tag" },
  ];
  return (
    <figure class="anatomy">
      <figcaption class="anatomy__caption">{caption}</figcaption>
      <p class="anatomy__ref">
        {segments.map((segment) => (
          <span key={segment.key} class="anatomy__part" data-part={segment.key}>
            <code class="anatomy__code">{segment.text}</code>
            <span class="anatomy__label">{segment.label}</span>
          </span>
        ))}
      </p>
    </figure>
  );
}
