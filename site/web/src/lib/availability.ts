import type { Tone } from "../components/Controls";
import type { Async } from "../hooks";
import type { ImageAvailability } from "../../../src/shared/types";

export type Availability = "checking" | "available" | "unavailable" | "unknown";

export const AVAILABILITY: Record<Availability, { label: string; tone: Tone }> = {
  checking: { label: "Checking", tone: "neutral" },
  available: { label: "Available", tone: "accent" },
  unavailable: { label: "Not yet available", tone: "highlight" },
  unknown: { label: "Not checked", tone: "neutral" },
};

export function availabilityOf(state: Async<ImageAvailability>): Availability {
  switch (state.status) {
    case "ready":
      return state.data.available ? "available" : "unavailable";
    case "error":
      return "unknown";
    default:
      return "checking";
  }
}
