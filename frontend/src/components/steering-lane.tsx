import "./steering-lane.css";

export type SteeringTone = "vwc" | "ec" | "neutral";

/** A compact horizontal position-vs-band bar shared across Zone and Current day:
 * shows where a live value sits relative to its target band or single target, using each series's
 * own calm hue on stock Home Assistant neutral surfaces and warning amber only when out of band. */
export function TargetTrack({
  value,
  band,
  target,
  min,
  max,
  tone = "neutral",
  abnormal = false,
}: {
  value: number | null;
  band?: readonly [number, number] | null;
  target?: number | null;
  min?: number;
  max?: number;
  tone?: SteeringTone;
  abnormal?: boolean;
}) {
  const known = [
    value,
    target ?? null,
    ...(band ?? []),
  ].filter((v): v is number => typeof v === "number" && Number.isFinite(v));
  if (!known.length || (!band && (target == null || !Number.isFinite(target)))) return null;
  const loKnown = Math.min(...known);
  const hiKnown = Math.max(...known);
  const pad = Math.max((hiKnown - loKnown) * 0.25, hiKnown * 0.06, 0.5);
  const lo = min ?? Math.max(0, loKnown - pad);
  const hi = max ?? hiKnown + pad;
  const span = Math.max(hi - lo, 1e-6);
  const pos = (v: number) => `${Math.max(0, Math.min(100, ((v - lo) / span) * 100)).toFixed(2)}%`;
  const bandLeft = band ? Math.max(0, Math.min(100, ((band[0] - lo) / span) * 100)) : null;
  const bandRight = band ? Math.max(0, Math.min(100, ((band[1] - lo) / span) * 100)) : null;
  return (
    <span
      className="target-track"
      data-tone={tone}
      data-abnormal={abnormal ? "" : undefined}
      aria-hidden="true"
    >
      {bandLeft !== null && bandRight !== null && (
        <span
          className="target-track-band"
          style={{
            left: `${bandLeft.toFixed(2)}%`,
            width: `${Math.max(3, bandRight - bandLeft).toFixed(2)}%`,
          }}
        />
      )}
      {!band && target != null && Number.isFinite(target) && (
        <span className="target-track-mark" style={{ left: pos(target) }} />
      )}
      {value !== null && Number.isFinite(value) && (
        <span className="target-track-pip" style={{ left: pos(value) }} />
      )}
    </span>
  );
}
