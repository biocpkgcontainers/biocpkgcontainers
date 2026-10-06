const PATHS = {
  search: "M10.5 17a6.5 6.5 0 1 0 0-13 6.5 6.5 0 0 0 0 13Zm4.8-1.7L20 20",
  copy: "M9 9h9.5A1.5 1.5 0 0 1 20 10.5V19a1 1 0 0 1-1 1h-8.5A1.5 1.5 0 0 1 9 18.5V9Zm6-1V5.5A1.5 1.5 0 0 0 13.5 4H5.5A1.5 1.5 0 0 0 4 5.5v8A1.5 1.5 0 0 0 5.5 15H8",
  check: "M5 12.5 9.5 17 19 7.5",
  close: "M6.5 6.5l11 11m0-11-11 11",
  plus: "M12 5.5v13M5.5 12h13",
  external: "M13.5 5H19v5.5M19 5l-8 8m6 1.5V18a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1V8a1 1 0 0 1 1-1h3.5",
  alert: "M12 4.5 20.5 19h-17L12 4.5Zm0 5.5v4m0 2.6v.1",
  info: "M12 20.5a8.5 8.5 0 1 0 0-17 8.5 8.5 0 0 0 0 17Zm0-9.5v5.5m0-8.6v.1",
  refresh: "M19.5 12a7.5 7.5 0 1 1-2.2-5.3M19.5 4.5v4.5H15",
  back: "M19 12H5.5m5.5-6-6 6 6 6",
  repo: "M6 4.5h11.5a1 1 0 0 1 1 1v13a1 1 0 0 1-1 1H6.5A1.5 1.5 0 0 1 5 18V5.5a1 1 0 0 1 1-1Zm-1 12h13.5M9 4.5v6l2-1.5 2 1.5v-6",
  pull: "M12 4v11m-4.5-4.5L12 15l4.5-4.5M5 19.5h14",
  trash: "M5 7h14M10 7V5h4v2m-6.5 0 .8 11.2a1 1 0 0 0 1 .8h5.4a1 1 0 0 0 1-.8L16.5 7",
} as const;

export type IconName = keyof typeof PATHS;

export function Icon({ name, size = 18, class: className }: { name: IconName; size?: number; class?: string }) {
  return (
    <svg
      class={className ? `icon ${className}` : "icon"}
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      stroke-width="1.75"
      stroke-linecap="round"
      stroke-linejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      <path d={PATHS[name]} />
    </svg>
  );
}
