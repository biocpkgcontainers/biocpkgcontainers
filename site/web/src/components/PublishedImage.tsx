import { imageResource } from "../api";
import { useResource } from "../hooks";
import { AVAILABILITY, availabilityOf, type Availability } from "../lib/availability";
import { Chip } from "./Controls";
import { Skeleton } from "./States";
import { TargetHead, TargetImage } from "./TargetImage";

export function useAvailability(ref: string | undefined): Availability {
  return availabilityOf(useResource(ref === undefined ? null : imageResource(ref)));
}

export function AvailabilityChip({ state }: { state: Availability }) {
  return <Chip tone={AVAILABILITY[state].tone}>{AVAILABILITY[state].label}</Chip>;
}

/** A published image of one target: the pull command once the image is public, otherwise its status. */
export function PublishedImage({ label, refs }: { label: string; refs: readonly string[] }) {
  const ref = refs[0];
  const state = useAvailability(ref);
  const status = <AvailabilityChip state={state} />;
  if (state === "available" || state === "unknown") {
    return (
      <TargetImage label={label} refs={refs} status={status}>
        {state === "unknown" && <p class="target-image__note">Whether this image is public could not be checked.</p>}
      </TargetImage>
    );
  }
  return (
    <div class="target-image">
      <TargetHead label={label} status={status} />
      {state === "checking" ? (
        <Skeleton lines={1} label={`Checking whether ${ref ?? "the image"} is available`} />
      ) : (
        <p class="target-image__note">
          Images are published in stages and this one is not public yet. Pull it as <code>{ref}</code> once it is.
        </p>
      )}
    </div>
  );
}
