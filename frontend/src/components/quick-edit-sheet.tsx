import { useEffect, useRef, useState } from "react";
import { ArrowRight, Check } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet";
import { TouchStepper } from "@/components/touch-stepper";
import type { Page } from "@/components/dashboard";
import { readsValue } from "@/lib/overlays";
import { buildSetpointPreview, validateSetpoint } from "@/lib/setpoint-preview";
import { settingWords } from "@/lib/setting-words";
import type { Change, Controller, Setting } from "@/lib/types";
import { offerUndo } from "@/lib/undo";
import { clock } from "@/lib/time";
import "./quick-edit-sheet.css";

const QUICK_KEYS = [
  "p1_minimum_shots",
  "p1_maximum_shots",
  "p1_maximum_extra_shots",
  "p1_initial_shot_size",
  "p1_target_vwc",
  "p2_vwc_threshold",
  "dryback_target",
] as const;

/** Settings not owned by an active Grow Plan (still writable directly in HA). */
const ALWAYS_LIVE_KEYS = new Set(["p1_minimum_shots", "p1_maximum_extra_shots", "p1_rise_pts"]);

/** 1-tap bottom sheet for fast mobile P1 & target adjustments directly from Today or Zone. */
export function QuickEditSheet({
  controller,
  zoneId,
  open,
  onOpenChange,
  navigate,
}: {
  controller: Controller;
  zoneId: number | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  navigate: (page: Page, zone?: number) => void;
}) {
  const [local, setLocal] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const latest = useRef(controller);
  latest.current = controller;

  useEffect(() => {
    if (open) {
      setLocal({});
      setError("");
    }
  }, [open, zoneId]);

  if (zoneId === null) return null;
  const { room, states, timeZone } = controller;
  const zone = room.zones.find((z) => z.id === zoneId);
  if (!zone) return null;

  const preview = buildSetpointPreview(room, states, zone.id, {});
  const planEngaged = room.strategy.engaged;
  const connected = ["live", "demo"].includes(controller.connection);

  // Resolve each quick key to its real HA Setting entity
  const prefix = room.room.prefix;
  const findField = (key: string): Setting | undefined => {
    if (preview.fields[key]) return preview.fields[key];
    const mode = preview.saved.mode;
    const suffix =
      key === "dryback_target" && mode
        ? `${mode.toLowerCase()}_dryback_target`
        : key;
    return (
      room.settings.find((s) => s.entityId === `number.crop_steering_${prefix}zone_${zone.id}_${suffix}`) ??
      room.settings.find((s) => s.entityId === `number.crop_steering_${prefix}${suffix}`)
    );
  };

  const fields = QUICK_KEYS.map((key) => {
    const field = findField(key);
    const words = settingWords(key);
    return field
      ? {
          key,
          field,
          label: words?.short ?? field.label,
          help: words?.help,
          lockedByPlan: planEngaged && !ALWAYS_LIVE_KEYS.has(key),
        }
      : null;
  }).filter((item): item is NonNullable<typeof item> => item !== null);

  const pending: { entityId: string; field: Setting; label: string; before: number | null; after: number }[] = [];
  let hasInvalid = false;
  for (const item of fields) {
    const raw = local[item.field.entityId];
    if (raw === undefined || item.lockedByPlan) continue;
    const err = validateSetpoint(item.field, raw);
    if (err) {
      hasInvalid = true;
      continue;
    }
    const next = Number(raw);
    if (item.field.value === null || Math.abs(next - item.field.value) > 1e-6) {
      pending.push({
        entityId: item.field.entityId,
        field: item.field,
        label: item.label,
        before: item.field.value,
        after: next,
      });
    }
  }

  async function apply() {
    if (!pending.length || hasInvalid || !connected) return;
    setBusy(true);
    setError("");
    const batch: Change[] = pending.map((p) => ({ entityId: p.entityId, value: p.after }));
    const undoEntries = pending
      .filter((p) => p.before !== null)
      .map((p) => ({ entityId: p.entityId, before: p.before!, after: p.after }));
    const zoneName = zone!.name;
    try {
      const result = await controller.write(batch);
      if (result.failed.length) {
        setError(result.failed.map((f) => f.reason).join(" · "));
        return;
      }
      onOpenChange(false);
      offerUndo({
        message: `${zoneName}: updated ${pending.length} ${pending.length === 1 ? "setting" : "settings"} (${clock(Date.now(), timeZone)}).`,
        undo: async () => {
          if (!undoEntries.length) return;
          const liveStates = latest.current.states;
          const stale = undoEntries.some((entry) => !readsValue(liveStates[entry.entityId], entry.after));
          if (stale) {
            throw new Error("A setting changed since you applied this edit. Nothing was undone.");
          }
          const back = await latest.current.write(
            undoEntries.map((entry) => ({ entityId: entry.entityId, value: entry.before })),
          );
          if (back.failed.length) throw new Error(back.failed[0].reason);
          toast(`${zoneName} settings restored.`);
        },
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Sheet side="bottom" open={open} onOpenChange={onOpenChange}>
      <SheetContent side="bottom" className="mobile-bottom-sheet quick-edit-sheet" data-quick-edit-sheet>
        <SheetHeader>
          <SheetTitle>Quick edit · {zone.name}</SheetTitle>
          <SheetDescription>
            {planEngaged
              ? "Active Grow Plan controls peak/re-water/dryback. P1 min & extra calibration shots are live-editable below."
              : "Tap − or + to tune P1 ramp shots and key moisture targets."}
          </SheetDescription>
        </SheetHeader>
        <div className="quick-edit-body">
          {fields.map(({ key, field, label, help, lockedByPlan }) => {
            const raw = local[field.entityId] ?? (field.value === null ? "" : String(field.value));
            const fieldErr = local[field.entityId] !== undefined ? validateSetpoint(field, raw) : "";
            const changed =
              !lockedByPlan &&
              local[field.entityId] !== undefined &&
              !fieldErr &&
              (field.value === null || Math.abs(Number(raw) - field.value) > 1e-6);
            return (
              <TouchStepper
                key={key}
                id={`quick-edit-${zone.id}-${key}`}
                label={lockedByPlan ? `${label} (Grow plan)` : label}
                help={help}
                value={raw}
                unit={field.unit}
                min={field.min}
                max={field.max}
                step={field.step}
                disabled={lockedByPlan || !connected || busy}
                changed={changed}
                error={fieldErr || undefined}
                onChange={(next) => setLocal((prev) => ({ ...prev, [field.entityId]: next }))}
              />
            );
          })}
          {error && (
            <p className="quick-edit-error" role="alert">
              {error}
            </p>
          )}
        </div>
        <div className="quick-edit-footer">
          <Button
            variant="outline"
            className="quick-edit-more"
            onClick={() => {
              onOpenChange(false);
              navigate(planEngaged ? "plan/schedule" : "plan/targets", zone.id);
            }}
          >
            {planEngaged ? "Open Grow plan" : "All targets"} <ArrowRight size={15} aria-hidden="true" />
          </Button>
          <Button
            className="quick-edit-apply"
            disabled={!pending.length || hasInvalid || busy || !connected}
            data-agent-confirm={`Apply ${pending.length} irrigation target change(s) to ${zone.name}`}
            onClick={() => void apply()}
          >
            <Check size={16} aria-hidden="true" />
            {busy ? "Saving…" : pending.length ? `Apply (${pending.length})` : "No changes"}
          </Button>
        </div>
      </SheetContent>
    </Sheet>
  );
}
