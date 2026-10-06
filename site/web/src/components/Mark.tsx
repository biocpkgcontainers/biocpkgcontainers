/** Three stacked slabs: a base image with layers added on top. */
const SLABS = [15, 9, 3];

function slab(y: number) {
  return {
    top: `M16 ${y}L28 ${y + 6}L16 ${y + 12}L4 ${y + 6}Z`,
    left: `M4 ${y + 6}L16 ${y + 12}V${y + 15}L4 ${y + 9}Z`,
    right: `M16 ${y + 12}L28 ${y + 6}V${y + 9}L16 ${y + 15}Z`,
  };
}

export function Mark({ size = 28, class: className }: { size?: number; class?: string }) {
  return (
    <svg
      class={className ? `mark ${className}` : "mark"}
      width={size}
      height={size}
      viewBox="0 0 32 32"
      aria-hidden="true"
      focusable="false"
    >
      {SLABS.map((y, i) => {
        const faces = slab(y);
        const tone = i === SLABS.length - 1 ? "mark__accent" : "mark__base";
        return (
          <g key={y} class={tone}>
            <path class="mark__top" d={faces.top} />
            <path class="mark__left" d={faces.left} />
            <path class="mark__right" d={faces.right} />
          </g>
        );
      })}
    </svg>
  );
}
