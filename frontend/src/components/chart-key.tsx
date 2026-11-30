import { useState } from "react";
import { ChevronDown } from "lucide-react";
import { useNarrow } from "@/lib/use-narrow";
import "./chart-key.css";

/** How a mark is drawn on the chart, so its swatch in the key looks the same. */
export type KeyMark =
  | "line" // solid line
  | "dash" // dashed line (targets, projections, plans)
  | "dot" // dotted line
  | "point" // a dot / marker on the line
  | "band" // shaded range (target band, lights-on, phase)
  | "bar" // a bar or block
  | "tick" // a short vertical tick (a shot, an event)
  | "now"; // the Now line

export interface KeyItem {
  mark: KeyMark;
  /** Any CSS colour, usually a token: "var(--chart-vwc)". The Now line ignores it. */
  color?: string;
  label: string;
  /** Optional detail after the label, muted: "target 30–36 %". */
  detail?: string;
}

/** One chart's key: every line, band and symbol the chart draws, each with a swatch drawn the same
 * way as on the chart. On narrow mobile viewports, legends with 4+ entries collapse behind a compact
 * toggle so the chart and live readings stay above the fold. */
export function ChartKey({ items, label = "Chart key", className }: { items: KeyItem[]; label?: string; className?: string }) {
  const narrow = useNarrow(720);
  const [open, setOpen] = useState(false);
  if (!items.length) return null;
  const collapsible = narrow && items.length >= 4;
  const list = (
    <ul className={className ? `chart-key ${className}` : "chart-key"} aria-label={label} data-chart-key>
      {items.map((item) => (
        <li key={`${item.mark}-${item.label}`} data-mark={item.mark}>
          <span
            className="chart-key-swatch"
            data-mark={item.mark}
            style={item.mark === "now" ? undefined : { ["--key-color" as string]: item.color ?? "currentColor" }}
            aria-hidden="true"
          />
          <span className="chart-key-label">{item.label}</span>
          {item.detail && <span className="chart-key-detail">{item.detail}</span>}
        </li>
      ))}
    </ul>
  );
  if (!collapsible) return list;
  return (
    <div className="chart-key-mobile" data-open={open || undefined}>
      <button
        type="button"
        className="chart-key-toggle"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
      >
        <span>Key ({items.length})</span>
        <ChevronDown size={14} aria-hidden="true" />
      </button>
      {open && list}
    </div>
  );
}

/** The key entry for the Now line every live chart draws. */
export const NOW_KEY: KeyItem = { mark: "now", label: "Now" };
