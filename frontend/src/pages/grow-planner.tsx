import { useLayoutEffect, useEffect, useRef, useState, type ReactNode } from "react";
import { flushSync } from "react-dom";
import {
  CalendarRange,
  ChevronDown,
  ChevronUp,
  Download,
  Upload,
  Save,
  Play,
  Pause,
  Plus,
  Copy,
  RefreshCw,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { InfoTip, UiTip } from "@/components/info-tip";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { WorkspaceHeading } from "@/components/irrigation-workspace";
import { Empty, number } from "@/components/dashboard";
import { GrowByStage } from "@/components/grow-by-stage";
import { PlanCellContext } from "@/components/plan-cell-context";
import { RecipeLibrary } from "@/components/recipe-library";
import { RecipeImport } from "@/components/recipe-import";
import { PresetsPanel } from "@/components/presets-panel";
import { FieldSuggestionLine, useSensorContext } from "@/components/sensor-context";
import { fieldCapacitySuggestion, suggestedDraft } from "@/lib/sensor-context";
import { syncPlanZones } from "@/lib/sync-plan-zones";
import type { Controller } from "@/lib/types";
import { errorText } from "@/lib/utils";
import { zonePlants } from "@/lib/water-view";
import type {
  GrowPlan,
  StrategyDocument,
  SteeringProfile,
  ScheduleBlock,
} from "@/lib/operator-types";
import {
  blockForDay,
  columnRange,
  dateForDay,
  exceptionOn,
  growDay,
  interpolate,
  localDate,
  parameterHelp,
  parameterLabels,
  parseBalance,
  parsePlanImport,
  planEdits,
  planErrors,
  planState,
  rangeBlock,
  replaceRange,
} from "@/lib/grow-plan";
import { PlannerDayCurve, ReferenceRows } from "@/components/planner-extras";
import { withReference } from "@/lib/plan-reference";
import { clock, dayLabel, lightsWindow, startOfDay } from "@/lib/time";
import { useNarrow } from "@/lib/use-narrow";
import "./grow-planner.css";

const HOUR = 3_600_000;
const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;
const hh = (hour: number) =>
  `${String(Math.floor(hour)).padStart(2, "0")}:${String(Math.round((hour % 1) * 60)).padStart(2, "0")}`;
/** The next lights-on after `now` on the room's clock, or null without its lights hours. */
function nextLightsOn(controller: Controller, now: number): number | null {
  const prefix = controller.room.room.prefix;
  const on = Number(controller.states[`number.crop_steering_${prefix}lights_on_hour`]?.state);
  const off = Number(controller.states[`number.crop_steering_${prefix}lights_off_hour`]?.state);
  if (!Number.isFinite(on) || !Number.isFinite(off)) return null;
  const tz = controller.timeZone;
  const today = startOfDay(now, tz);
  const at = (day: number) => lightsWindow(day, hh(on), hh(off), tz).on;
  const first = at(today);
  return first > now ? first : at(startOfDay(today + 36 * HOUR, tz));
}

const moves: Record<string, [number, number]> = {
  ArrowUp: [-1, 0],
  ArrowDown: [1, 0],
  ArrowLeft: [0, -1],
  ArrowRight: [0, 1],
};

/** Under a grid cell's balance: the profile's name and, in week view, the dryback, re-water point
 * and P2 EC the engine will run at that balance. */
function CellSummary({
  profile,
  bias,
  limits,
  detail,
}: {
  profile: SteeringProfile | undefined;
  bias: number;
  limits: Parameters<typeof interpolate>[2];
  detail: boolean;
}) {
  if (!profile) return <small>Missing profile</small>;
  const v = interpolate(profile, bias, limits);
  return (
    <span className="calendar-cell-summary">
      <strong>{profile.name}</strong>
      {detail && (
        <>
          {v.dryback_target !== undefined && <small>Dryback {v.dryback_target}%</small>}
          {v.p2_vwc_threshold !== undefined && <small>Re-water {v.p2_vwc_threshold}%</small>}
          {v.ec_target_p2 !== undefined && <small>EC {v.ec_target_p2}</small>}
        </>
      )}
    </span>
  );
}

export function GrowPlanner({
  controller,
  onDirtyChange,
  selectedZone,
  onZoneChange,
  embedded = false,
  active = true,
  renderCurve,
}: {
  controller: Controller;
  onDirtyChange: (dirty: boolean) => void;
  selectedZone?: number;
  onZoneChange?: (zoneId: number) => void;
  embedded?: boolean;
  active?: boolean;
  renderCurve?: (curve: ReactNode) => ReactNode;
}) {
  const [document, setDocument] = useState<StrategyDocument | null>(null);
  const [plan, setPlan] = useState<GrowPlan | null>(null);
  const [zoneId, setZoneId] = useState(selectedZone ?? controller.room.zones[0]?.id ?? 1);
  useEffect(() => {
    if (selectedZone !== undefined) setZoneId(selectedZone);
  }, [selectedZone]);
  const [day, setDay] = useState(1);
  const [granularity, setGranularity] = useState<"week" | "day">("week");
  const [tab, setTab] = useState<"calendar" | "profiles" | "recipes">("calendar");
  const narrow = useNarrow(720);
  const [showMobileCurve, setShowMobileCurve] = useState(false);
  const [showMobileGrid, setShowMobileGrid] = useState(false);
  const [advanced, setAdvanced] = useState(embedded);
  const [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [notice, setNotice] = useState("");
  const [review, setReview] = useState<"save" | "activate" | "disarm" | null>(null);
  const [libraryDirty, setLibraryDirty] = useState(false);
  const [preview, setPreview] = useState<StrategyDocument | null>(null);
  // A balance being typed into the grid, and the last entry that was refused.
  const [cell, setCell] = useState<{ zone: number; col: number; text: string } | null>(null);
  const [rejected, setRejected] = useState("");
  const importRef = useRef<HTMLInputElement>(null);
  const gridRef = useRef<HTMLDivElement>(null);
  const dirty = !!plan && !!document && JSON.stringify(plan) !== JSON.stringify(document.plan);
  useLayoutEffect(() => {
    onDirtyChange(dirty || libraryDirty);
    return () => onDirtyChange(false);
  }, [dirty, libraryDirty, onDirtyChange]);
  const loadVersion = useRef(0);
  async function load() {
    if (!controller.roomId) return;
    const version = ++loadVersion.current;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const value = await controller.operator<StrategyDocument>("strategy_get");
      if (version !== loadVersion.current) return;
      if (!value.plan || !value.catalog)
        throw new Error("Update the integration to use grow plans.");
      setDocument(value);
      setPlan(structuredClone(value.plan));
      const first = value.plan.zones.find((z) => z.zone_id === zoneId) || value.plan.zones[0];
      if (first) {
        setZoneId(first.zone_id);
        setDay(Math.max(1, Math.min(366, growDay(first.start_date, localDate()))));
      }
    } catch (e) {
      if (version === loadVersion.current) setError(errorText(e));
    } finally {
      if (version === loadVersion.current) setBusy(false);
    }
  }
  useEffect(() => {
    if (active && !document && ["live", "demo"].includes(controller.connection)) void load();
    if (!active) setBusy(false);
    return () => {
      ++loadVersion.current;
    };
  }, [controller.roomId, controller.connection, active]);
  const statusContext = useRef({ document, dirty, busy, review });
  statusContext.current = { document, dirty, busy, review };
  useEffect(() => {
    if (!active || !document || dirty || !["live", "demo"].includes(controller.connection)) return;
    let cancelled = false,
      reading = false;
    const refreshStatus = async () => {
      const before = statusContext.current;
      if (cancelled || reading || !before.document || before.dirty || before.busy || before.review)
        return;
      reading = true;
      try {
        const next = await controller.operator<StrategyDocument>("strategy_get");
        const current = statusContext.current;
        // Reads cannot be allowed to replace edits or a newer explicit load/save result.
        if (
          cancelled ||
          current.dirty ||
          current.busy ||
          current.review ||
          current.document !== before.document
        )
          return;
        if (next.room_id !== controller.roomId || !next.plan || !next.catalog) return;
        setDocument(next);
        setPlan(structuredClone(next.plan));
        // Deliberately retain the selected zone, preview day, tab and local review messages.
      } catch {
        // The normal connection monitor reports transport outages. Retry quietly next interval.
      } finally {
        reading = false;
      }
    };
    const timer = window.setInterval(() => void refreshStatus(), 20_000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [controller.roomId, controller.connection, Boolean(document), dirty, active]);
  const zonePlan = plan?.zones.find((z) => z.zone_id === zoneId);
  const currentBlock = blockForDay(zonePlan, day);
  const profile =
    plan?.profiles.find((p) => p.id === currentBlock?.profile_id) || plan?.profiles[0];
  const limits = document?.catalog[String(zoneId)] || {};
  const errors = plan && document ? planErrors(plan, document.catalog) : [];
  const editable = document?.status === "draft";
  const connected = ["live", "demo"].includes(controller.connection);
  const disabled = busy || !editable || !connected;
  const activeZoneIds = controller.room.zones.map((zone) => zone.id);
  const zoneMismatch =
    !!plan &&
    (activeZoneIds.length !== plan.zones.length ||
      activeZoneIds.some((id) => !plan.zones.some((zone) => zone.zone_id === id)));
  function updateZonesFromSetup() {
    if (!plan || !document || disabled) return;
    const result = syncPlanZones(plan, activeZoneIds, document.catalog, localDate());
    setPlan(result.plan);
    setPreview(null);
    if (!activeZoneIds.includes(zoneId)) {
      setZoneId(activeZoneIds[0] || 1);
      setDay(1);
    }
    setNotice(
      `Local draft updated: ${result.added.length} zone assignments added; ${result.removed.length} archived assignments removed. Existing profiles are retained. Review and save before arming.${result.unseeded.length ? " Current values are unavailable for zones " + result.unseeded.join(", ") + "; supply their endpoints before saving." : ""}`,
    );
  }
  const firstDay = granularity === "week" ? Math.floor((day - 1) / 7) * 7 + 1 : day;
  const lastDay = granularity === "week" ? Math.min(366, firstDay + 6) : day;
  const lastScheduled = Math.max(
    84,
    ...(plan?.zones.flatMap((z) => z.schedule.map((b) => b.end_day)) || []),
  );
  const columns =
    granularity === "week" ? Math.ceil(lastScheduled / 7) : Math.min(lastScheduled, 366);
  const selectedColumn = granularity === "week" ? Math.floor((day - 1) / 7) : day - 1;
  const typedBalance = cell?.text.trim() ? parseBalance(cell.text) : null;
  const typed = typedBalance && "value" in typedBalance ? typedBalance.value : null;
  const cellError = typedBalance && "error" in typedBalance ? typedBalance.error : "";
  const liveZone = controller.room.zones.find((z) => z.id === zoneId);
  // "day 38 of 63": today's grow day of the selected zone against its schedule's last day.
  const today = zonePlan ? growDay(zonePlan.start_date, localDate()) : NaN;
  const planDays = Math.max(0, ...(zonePlan?.schedule.map((b) => b.end_day) ?? []));
  const dayOf = today >= 1 && today <= planDays ? `day ${today} of ${planDays}` : "";
  const armAt = nextLightsOn(controller, Date.now());
  const exception = exceptionOn(zonePlan, day);
  const savedException = exceptionOn(
    document?.plan.zones.find((z) => z.zone_id === zoneId),
    day,
  );
  const exceptionInDraft =
    !!exception && JSON.stringify(exception) !== JSON.stringify(savedException);
  // Recorded probe behaviour for the endpoints tab: the chart, and the field-capacity suggestion.
  const sensor = useSensorContext(
    controller,
    liveZone,
    connected && advanced && tab === "profiles",
  );
  const learnedPeak = liveZone?.auto?.learnedPeak ?? null;
  const capacitySuggestion = fieldCapacitySuggestion(learnedPeak, sensor.vwc.stats, sensor.hours);
  const capacityDraft =
    capacitySuggestion && limits.field_capacity
      ? suggestedDraft(capacitySuggestion.value, limits.field_capacity)
      : null;
  function setZone(next: number) {
    setZoneId(next);
    onZoneChange?.(next);
    setPreview(null);
  }
  function updateBlock(patch: Partial<ScheduleBlock>) {
    if (!plan || !zonePlan || !profile || disabled) return;
    const block = {
      start_day: firstDay,
      end_day: lastDay,
      profile_id: currentBlock?.profile_id || profile.id,
      bias: currentBlock?.bias ?? 50,
      ...patch,
    };
    setPlan({
      ...plan,
      zones: plan.zones.map((z) =>
        z.zone_id === zoneId ? { ...z, schedule: replaceRange(z.schedule, block) } : z,
      ),
    });
    setNotice("");
    setPreview(null);
  }
  // Focusing a grid cell selects it, so a typed balance edits the same block as the slider.
  function applyBalance(bias: number) {
    // The plan can turn read only while a value is typed (disconnected, busy or armed elsewhere).
    if (disabled) setRejected(`${bias}% was not applied: the plan cannot be edited right now.`);
    else if (
      zonePlan &&
      (rangeBlock(zonePlan, firstDay, lastDay).mixed || currentBlock?.bias !== bias)
    )
      updateBlock({ bias });
  }
  function leaveCell() {
    if (!cell) return;
    if (cellError)
      setRejected(
        `${liveZone?.name || "Zone " + zoneId}, ${granularity === "week" ? "week " + (selectedColumn + 1) : "day " + day}: “${cell.text.trim()}” was not applied. ${cellError}`,
      );
    else if (typed !== null) applyBalance(typed);
    setCell(null);
  }
  function cellKey(e: React.KeyboardEvent<HTMLInputElement>, row: number, col: number) {
    const input = e.currentTarget,
      move = moves[e.key];
    if (move && !e.altKey && !e.ctrlKey && !e.metaKey && !e.shiftKey) {
      e.preventDefault();
      gridRef.current
        ?.querySelector<HTMLInputElement>(`[data-cell="${row + move[0]}:${col + move[1]}"]`)
        ?.focus();
    } else if ((e.key === "Enter" && !cellError) || (e.key === "Escape" && cell)) {
      e.preventDefault();
      // Render the applied or restored value now, so it is selected ready to type over.
      flushSync(() => {
        if (e.key === "Enter" && typed !== null) applyBalance(typed);
        setCell(null);
      });
      input.select();
    }
  }
  /** A day set apart from its block: the grid moves to days and focuses that day, whose balance
   * then changes that day only. */
  function addException() {
    if (!plan || disabled) return;
    const target = day;
    flushSync(() => setGranularity("day"));
    const row = plan.zones.findIndex((z) => z.zone_id === zoneId);
    gridRef.current?.querySelector<HTMLInputElement>(`[data-cell="${row}:${target - 1}"]`)?.focus();
    setNotice(`Type a balance for day ${target} in the grid: it changes that day only.`);
  }
  function editProfile(side: "vegetative" | "generative", key: string, value: number) {
    if (!plan || !profile || disabled) return;
    setPlan({
      ...plan,
      profiles: plan.profiles.map((p) =>
        p.id === profile.id ? { ...p, [side]: { ...p[side], [key]: value } } : p,
      ),
    });
    setPreview(null);
    setNotice("");
  }
  function curveEdit(key: string, value: number) {
    // Moving a target makes the effective value explicit at both endpoints for this profile.
    if (!plan || !profile || disabled) return;
    setPlan({
      ...plan,
      profiles: plan.profiles.map((p) =>
        p.id === profile.id
          ? {
              ...p,
              vegetative: { ...p.vegetative, [key]: value },
              generative: { ...p.generative, [key]: value },
            }
          : p,
      ),
    });
    setNotice("Curve target updated at both endpoints of this profile. Review before saving.");
    setPreview(null);
  }
  async function previewPlan() {
    if (!plan || !zonePlan) return;
    setBusy(true);
    setError("");
    try {
      const result = await controller.operator<StrategyDocument>("strategy_preview", {
        plan,
        date: dateForDay(zonePlan.start_date, day),
      });
      setPreview(result);
      setReview("save");
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }
  async function commit() {
    if (!document || !plan || !review) return;
    setBusy(true);
    setError("");
    try {
      const result = await controller.operator<StrategyDocument>(
        review === "save"
          ? "strategy_save"
          : review === "activate"
            ? "strategy_activate"
            : "strategy_disarm",
        review === "save"
          ? { plan, expected_revision: document.revision }
          : review === "activate"
            ? { expected_revision: document.revision }
            : {},
      );
      setDocument(result);
      setPlan(structuredClone(result.plan));
      setReview(null);
      setNotice(
        review === "save"
          ? "Draft saved to Home Assistant. It is not active."
          : review === "activate"
            ? "Plan armed for the next lights-on boundary."
            : "Plan disarm requested; active targets remain until the next boundary.",
      );
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }
  function exportPlan() {
    if (!plan) return;
    const url = URL.createObjectURL(
      new Blob(
        [
          JSON.stringify(
            { format: "crop-steering-plan", room_name: controller.room.room.name, plan },
            null,
            2,
          ),
        ],
        { type: "application/json" },
      ),
    );
    const a = window.document.createElement("a");
    a.href = url;
    a.download = "crop-steering-plan.json";
    a.click();
    URL.revokeObjectURL(url);
  }
  async function importPlan(file?: File) {
    if (!file) return;
    setError("");
    try {
      const value = parsePlanImport(await file.text());
      if (value.zones.some((z) => !controller.room.zones.some((actual) => actual.id === z.zone_id)))
        throw new Error("The file contains zones not present in this room. Map the room first.");
      setPlan(value);
      setNotice(
        "Plan imported as a local draft. Check endpoints and zone assignments before saving.",
      );
    } catch (e) {
      setError(errorText(e));
    }
    if (importRef.current) importRef.current.value = "";
  }
  if (!controller.roomId)
    return (
      <>
        <WorkspaceHeading title="Calendar" embedded={embedded} />
        {!embedded && <GrowByStage controller={controller} />}
        <Empty
          title="Add or select a room"
          detail="Room and zone configuration comes first."
          action={
            <Button asChild>
              <a href="#/equipment/setup">Open room setup</a>
            </Button>
          }
        />
      </>
    );
  return (
    <>
      <WorkspaceHeading
        embedded={embedded}
        title="Calendar"
        description="Saving a grow plan does not start it: armed, it sets each zone's targets from the next lights-on."
        action={
          <div className="workspace-actions">
            <Button variant="outline" onClick={exportPlan} disabled={!plan}>
              <Download size={16} />
              Export
            </Button>
            <Button
              variant="outline"
              disabled={disabled || !plan}
              onClick={() => importRef.current?.click()}
            >
              <Upload size={16} />
              Import
            </Button>
            <UiTip copyKey="import grow plan" />
          </div>
        }
      />
      {renderCurve &&
        renderCurve(
          profile && currentBlock ? (
            narrow && !showMobileCurve ? (
              <button
                type="button"
                className="targets-curve-toggle"
                data-plan-curve-toggle
                aria-expanded={false}
                onClick={() => setShowMobileCurve(true)}
              >
                <span>
                  <strong>
                    {liveZone?.name} · Grow day {day} curve preview
                  </strong>
                  <small>
                    {profile.name} · {currentBlock.bias}% generative
                    {zonePlan ? ` · ${dateForDay(zonePlan.start_date, day)}` : ""}
                  </small>
                </span>
                <ChevronDown size={18} aria-hidden="true" />
              </button>
            ) : (
              <section className="setpoint-preview" aria-label="Calendar planning reference">
                <div className="setpoint-preview-context">
                  <strong>
                    {liveZone?.name} · grow day {day}
                    {zonePlan ? ` · ${dateForDay(zonePlan.start_date, day)}` : ""}
                  </strong>
                  {narrow && (
                    <Button
                      variant="outline"
                      size="sm"
                      onClick={() => setShowMobileCurve(false)}
                      aria-expanded={true}
                    >
                      Hide preview <ChevronUp size={15} aria-hidden="true" />
                    </Button>
                  )}
                </div>
                <p className="muted small">
                  {dirty ? "Unsaved schedule draft" : "Saved schedule"} · planning reference. Saving
                  and arming are separate actions. Chart changes update both endpoints of the selected
                  profile.
                </p>
                <PlannerDayCurve
                  controller={controller}
                  zoneId={zoneId}
                  parameters={interpolate(profile, currentBlock.bias, limits)}
                  onChange={disabled ? undefined : curveEdit}
                  showEc
                  live={day === today}
                />
              </section>
            )
          ) : (
            <p className="workspace-message">
              Select a scheduled day and profile to preview its targets.
            </p>
          ),
        )}
      <input
        ref={importRef}
        type="file"
        accept="application/json,.json"
        className="sr-only"
        aria-label="Import grow plan"
        onChange={(e) => void importPlan(e.target.files?.[0])}
      />
      {embedded ? (
        <details className="irrigation-stage-guide">
          <summary>Stage guide for this run</summary>
          <p className="muted">
            Reference only. The planning canvas shows the selected schedule’s targets.
          </p>
          <GrowByStage controller={controller} />
        </details>
      ) : (
        <GrowByStage controller={controller} />
      )}
      <div className="plan-layout">
        <div className="plan-main">
          {error && (
            <div className="workspace-message error" role="alert">
              {error}
              {dirty && (
                <p>
                  Your local draft is retained. Export it before discarding changes and reloading
                  the stored plan.
                </p>
              )}
            </div>
          )}
          {notice && (
            <div className="workspace-message" role="status">
              {notice}
            </div>
          )}
          {!plan || !document ? (
            <section className="panel workspace-card">
              <Empty
                title={busy ? "Loading grow plan" : "Grow planner needs the updated integration"}
                detail="Install the current Crop Steering integration and controller to store and run zone plans. You can explore the complete workflow in demo mode."
                action={
                  <div className="workspace-actions">
                    <Button onClick={() => void load()} disabled={busy}>
                      <RefreshCw size={16} />
                      Retry
                    </Button>
                    <Button asChild variant="outline">
                      <a href="#/equipment/setup">Installation & setup</a>
                    </Button>
                  </div>
                }
              />
            </section>
          ) : (
            <>
              <div className="plan-head">
                <div className="plan-head-title">
                  <h2>{controller.room.room.name} grow plan</h2>
                  <span className="muted">
                    {[plan.name?.trim() || "Unnamed plan", dayOf].filter(Boolean).join(" · ")}
                  </span>
                  <span className="plan-state" data-status={document.status}>
                    {document.status === "active" && planState(document).label === "Active"
                      ? "Armed · running"
                      : planState(document).label}
                  </span>
                </div>
                <div className="plan-draft-bar" data-dirty={dirty || undefined}>
                  {document.status === "draft" ? (
                    <>
                      <span>
                        {dirty
                          ? `Draft · ${plural(planEdits(document.plan, plan), "edit")}, not live yet`
                          : "Saved · not live yet"}
                      </span>
                      {dirty && (
                        <Button
                          variant="outline"
                          onClick={() => {
                            setPlan(structuredClone(document.plan));
                            setNotice("");
                          }}
                          disabled={busy}
                        >
                          Discard draft
                        </Button>
                      )}
                      {dirty ? (
                        <Button
                          onClick={() => void previewPlan()}
                          disabled={disabled || errors.length > 0}
                        >
                          <Save size={16} />
                          Review & save
                        </Button>
                      ) : (
                        <Button
                          disabled={
                            busy ||
                            errors.length > 0 ||
                            !document.capabilities.controller_supported ||
                            !connected
                          }
                          onClick={() => setReview("activate")}
                        >
                          <Play size={16} />
                          {armAt === null
                            ? "Arm at next lights-on"
                            : `Arm at lights-on, ${dayLabel(armAt, controller.timeZone).split(" ")[0]} ${clock(armAt, controller.timeZone)}`}
                        </Button>
                      )}
                    </>
                  ) : (
                    <Button
                      variant="outline"
                      disabled={busy || document.status === "disarming" || !connected}
                      onClick={() => setReview("disarm")}
                    >
                      <Pause size={16} />
                      Disarm plan
                    </Button>
                  )}
                </div>
              </div>
              <p className="plan-state-why">{planState(document).sentence}</p>
              <section className="panel workspace-card plan-toolbar">
                <div>
                  <p className="muted small">
                    Revision {document.revision} ·{" "}
                    {controller.demo ? "Isolated sample plan" : "Stored in Home Assistant"}
                  </p>
                  <span className="label-with-tip">
                    <Label htmlFor="plan-name">Plan name (optional)</Label>
                    <UiTip copyKey="plan name (optional)" />
                  </span>
                  <Input
                    id="plan-name"
                    maxLength={100}
                    disabled={disabled}
                    value={plan.name ?? ""}
                    placeholder="AI assistant plan line"
                    onChange={(e) => {
                      const { name: _old, ...unnamed } = plan;
                      setPlan(
                        e.target.value.trim() ? { ...unnamed, name: e.target.value } : unnamed,
                      );
                    }}
                  />
                </div>
                <div className="workspace-actions">
                  <Button
                    variant="outline"
                    disabled={busy || dirty || !connected}
                    onClick={() => void load()}
                    title={
                      dirty
                        ? "Export or discard your local draft before reloading"
                        : "Fetch the latest stored revision"
                    }
                  >
                    <RefreshCw size={16} />
                    Reload stored plan
                  </Button>
                  {!dirty && (
                    <Button
                      variant="outline"
                      onClick={() => void previewPlan()}
                      disabled={disabled || errors.length > 0}
                    >
                      <Save size={16} />
                      Validate preview
                    </Button>
                  )}
                </div>
              </section>
              {zoneMismatch && (
                <div className="workspace-message">
                  <p>
                    Setup's active zones differ from this stored plan. Export first if you need a
                    copy. Updating creates a local draft, preserves existing active schedules,
                    removes archived assignments and starts new zones from their current values at
                    both endpoints.
                  </p>
                  <Button variant="outline" disabled={disabled} onClick={updateZonesFromSetup}>
                    Update zones from setup
                  </Button>
                  <UiTip copyKey="update zones from setup" />
                  {!editable && (
                    <p>Disarm and wait for draft status before updating zone assignments.</p>
                  )}
                </div>
              )}
              {!document.capabilities.controller_supported && (
                <div className="workspace-message">
                  Controller update required before activation. Plans can still be drafted and
                  previewed.
                </div>
              )}
              {!editable && (
                <div className="workspace-message">
                  This plan is {document.status}. Disarm it before editing. Active targets change
                  only at the next lights-on boundary.
                </div>
              )}
              {!!errors.length && (
                <details className="workspace-message error">
                  <summary>
                    {errors.length} item{errors.length === 1 ? "" : "s"} to resolve before saving
                  </summary>
                  <ul>
                    {errors.map((e) => (
                      <li key={e}>{e}</li>
                    ))}
                  </ul>
                </details>
              )}
              <details
                className="plan-advanced"
                open={advanced}
                onToggle={(event) => setAdvanced((event.currentTarget as HTMLDetailsElement).open)}
              >
                <summary>{embedded ? "Calendar & profiles" : "Advanced plan settings"}</summary>
                <div className="workspace-tabs" role="tablist" aria-label="Grow planner view">
                  <button
                    role="tab"
                    aria-selected={tab === "calendar"}
                    onClick={() => setTab("calendar")}
                  >
                    Steering balance
                  </button>
                  <button
                    role="tab"
                    aria-selected={tab === "profiles"}
                    onClick={() => setTab("profiles")}
                  >
                    Endpoint profiles
                  </button>
                  <button
                    role="tab"
                    aria-selected={tab === "recipes"}
                    onClick={() => setTab("recipes")}
                  >
                    Recipes
                  </button>
                </div>
                {tab === "recipes" && (
                  <>
                    <div className="plan-browser-heading">
                      <h2>On this browser</h2>
                      <p className="muted small">
                        Recipes kept in this browser only. Presets are stored on the controller.
                      </p>
                    </div>
                    <RecipeLibrary
                      key={`${controller.roomId}:${controller.demo ? "demo" : "live"}`}
                      roomId={controller.roomId}
                      roomName={controller.room.room.name}
                      demo={controller.demo}
                      plan={plan}
                      catalog={document.catalog}
                      activeZoneIds={activeZoneIds}
                      dirty={dirty}
                      canLoad={!disabled && !controller.room.strategy.engaged}
                      onDirtyChange={setLibraryDirty}
                      onLoad={(next) => {
                        if (disabled || controller.room.strategy.engaged)
                          throw new Error(
                            "The grow plan cannot accept a recipe while active, armed, busy or disconnected.",
                          );
                        setPlan(next);
                        setPreview(null);
                        setError("");
                        setNotice(
                          "Recipe loaded into the local draft. Current zone start dates are retained. Review and save before arming.",
                        );
                      }}
                    />
                    <RecipeImport key={`import:${controller.roomId}`} controller={controller} />
                  </>
                )}
                {tab === "calendar" && (
                  <>
                    {(!narrow || showMobileGrid) ? (
                    <section className="panel workspace-card">
                      <div className="workspace-section-heading">
                        <div>
                          <h2>Grow overview</h2>
                          <p className="muted">
                            Each row is a zone. Type a balance (0–100% generative) into a week or
                            day; Enter applies, Esc cancels, arrows move.
                          </p>
                        </div>
                        <div className="workspace-actions">
                          <Button
                            variant={granularity === "week" ? "default" : "outline"}
                            onClick={() => setGranularity("week")}
                          >
                            Weeks
                          </Button>
                          <Button
                            variant={granularity === "day" ? "default" : "outline"}
                            onClick={() => setGranularity("day")}
                          >
                            Days
                          </Button>
                          {narrow && (
                            <Button
                              variant="outline"
                              onClick={() => setShowMobileGrid(false)}
                            >
                              Hide grid
                            </Button>
                          )}
                        </div>
                      </div>
                      <div
                        className="plan-calendar-scroll"
                        tabIndex={0}
                        role="region"
                        aria-label="Grow schedule"
                      >
                        <div
                          className="plan-calendar"
                          ref={gridRef}
                          style={{
                            gridTemplateColumns:
                              "150px repeat(" +
                              columns +
                              ", minmax(" +
                              (granularity === "week" ? 76 : 45) +
                              "px, 1fr))",
                          }}
                        >
                          <div className="calendar-label">Zone / grow age</div>
                          {Array.from({ length: columns }, (_, i) => (
                            <div key={i} className="calendar-heading">
                              {granularity === "week" ? "Week " + (i + 1) : "D" + (i + 1)}
                            </div>
                          ))}
                          {plan.zones.map((z, row) => {
                            const name =
                              controller.room.zones.find((x) => x.id === z.zone_id)?.name ||
                              "Zone " + z.zone_id;
                            return (
                              <div className="calendar-row" key={z.zone_id}>
                                <button
                                  className="calendar-label"
                                  onClick={() => setZone(z.zone_id)}
                                >
                                  {name}
                                  <small>{z.start_date}</small>
                                </button>
                                {Array.from({ length: columns }, (_, i) => {
                                  const { start: d, end } = columnRange(granularity, i);
                                  const { block: b, mixed } = rangeBlock(z, d, end);
                                  const selected =
                                    z.zone_id === zoneId &&
                                    day >= d &&
                                    day < d + (granularity === "week" ? 7 : 1);
                                  const editing = cell?.zone === z.zone_id && cell.col === i;
                                  const invalid = editing && !!cellError;
                                  return (
                                    <label
                                      key={i}
                                      className={
                                        "calendar-cell" +
                                        (selected ? " selected" : "") +
                                        (editing ? " editing" : "") +
                                        (invalid ? " invalid" : "")
                                      }
                                      style={
                                        { "--bias": String(b?.bias ?? 0) } as React.CSSProperties
                                      }
                                    >
                                      <input
                                        data-cell={row + ":" + i}
                                        aria-label={
                                          name +
                                          ", " +
                                          (granularity === "week"
                                            ? "week " + (i + 1)
                                            : "day " + d) +
                                          ", steering balance percent generative"
                                        }
                                        aria-invalid={invalid || undefined}
                                        aria-describedby={invalid ? "plan-cell-message" : undefined}
                                        inputMode="numeric"
                                        autoComplete="off"
                                        readOnly={disabled}
                                        placeholder={mixed ? "Mixed" : "—"}
                                        value={
                                          editing ? cell.text : mixed || !b ? "" : b.bias + "%"
                                        }
                                        onFocus={(e) => {
                                          setZone(z.zone_id);
                                          setDay(d);
                                          e.currentTarget.select();
                                        }}
                                        // A click after focus would drop the selection that lets typing replace the value.
                                        onClick={(e) => !editing && e.currentTarget.select()}
                                        onChange={(e) => {
                                          setCell({
                                            zone: z.zone_id,
                                            col: i,
                                            text: e.target.value,
                                          });
                                          setRejected("");
                                        }}
                                        onKeyDown={(e) => cellKey(e, row, i)}
                                        onBlur={leaveCell}
                                      />
                                      {b ? (
                                        <CellSummary
                                          profile={plan?.profiles.find((p) => p.id === b.profile_id)}
                                          bias={b.bias}
                                          limits={document?.catalog[String(z.zone_id)]}
                                          detail={granularity === "week" && !mixed}
                                        />
                                      ) : (
                                        <small>No plan</small>
                                      )}
                                    </label>
                                  );
                                })}
                              </div>
                            );
                          })}
                        </div>
                      </div>
                      <p id="plan-cell-message" className="plan-cell-message" aria-live="polite">
                        {cellError || rejected}
                      </p>
                      {zonePlan && selectedColumn < columns && (
                        <PlanCellContext
                          zone={zonePlan}
                          name={liveZone?.name || "Zone " + zoneId}
                          live={liveZone}
                          livePlants={liveZone ? zonePlants(controller, liveZone.id) : null}
                          profile={profile}
                          limits={limits}
                          granularity={granularity}
                          column={selectedColumn}
                          columns={columns}
                          typed={typed}
                          readOnly={disabled}
                        />
                      )}
                      {zonePlan &&
                        (exception ? (
                          <div
                            className="plan-exception"
                            data-draft={exceptionInDraft || undefined}
                          >
                            <span className="eyebrow">
                              {exceptionInDraft ? "Exception · in draft" : "Exception"}
                            </span>
                            <InfoTip
                              label="Exception"
                              copy={{ tooltip: "A one-day schedule block" }}
                            />
                            <p>
                              Day {day}: {exception.bias}% generative,{" "}
                              {plan.profiles.find((p) => p.id === exception.profile_id)?.name ??
                                "no profile"}
                              .
                              {(() => {
                                const around =
                                  blockForDay(zonePlan, day - 1) ?? blockForDay(zonePlan, day + 1);
                                return around
                                  ? ` The days around it: ${around.bias}% generative.`
                                  : "";
                              })()}
                            </p>
                          </div>
                        ) : (
                          <Button
                            variant="outline"
                            className="plan-exception-add"
                            disabled={disabled}
                            onClick={addException}
                          >
                            Add exception on day {day}
                          </Button>
                        ))}
                    </section>
                    ) : (
                      <button
                        type="button"
                        className="targets-curve-toggle plan-grid-toggle"
                        data-plan-grid-toggle
                        aria-expanded={false}
                        onClick={() => setShowMobileGrid(true)}
                      >
                        <span>
                          <strong>Week / day balance grid</strong>
                          <small>
                            Edit blocks below with touch controls, or open the full {columns}-week matrix
                          </small>
                        </span>
                        <ChevronDown size={18} aria-hidden="true" />
                      </button>
                    )}
                    <section className="panel workspace-card">
                      <div className="workspace-section-heading">
                        <div>
                          <h2>
                            {liveZone?.name || "Zone " + zoneId} ·{" "}
                            {granularity === "week"
                              ? "days " + firstDay + "–" + lastDay
                              : "day " + day}
                          </h2>
                          <p className="muted">
                            {zonePlan ? dateForDay(zonePlan.start_date, firstDay) : ""} ·{" "}
                            {profile?.name || "Choose a profile"}
                          </p>
                        </div>
                        <div className="workspace-actions">
                          <span className="label-with-tip">
                            <Label htmlFor="preview-grow-day">Preview day</Label>
                            <UiTip copyKey="preview day" />
                          </span>
                          <Input
                            id="preview-grow-day"
                            type="number"
                            min={1}
                            max={366}
                            value={day}
                            onChange={(e) => {
                              const n = Number(e.target.value);
                              if (Number.isInteger(n) && n >= 1 && n <= 366) setDay(n);
                            }}
                            className="short-input"
                          />
                        </div>
                      </div>
                      <div className="workspace-form-grid">
                        <div>
                          <span className="label-with-tip">
                            <Label htmlFor="zone-start-date">Zone start date</Label>
                            <UiTip copyKey="zone grow start date" />
                          </span>
                          <Input
                            id="zone-start-date"
                            type="date"
                            disabled={disabled}
                            value={zonePlan?.start_date || ""}
                            onChange={(e) =>
                              setPlan({
                                ...plan,
                                zones: plan.zones.map((z) =>
                                  z.zone_id === zoneId ? { ...z, start_date: e.target.value } : z,
                                ),
                              })
                            }
                          />
                        </div>
                        <div>
                          <span className="label-with-tip">
                            <Label htmlFor="block-profile">Endpoint profile</Label>
                            <UiTip copyKey="endpoint profile" />
                          </span>
                          <select
                            id="block-profile"
                            value={profile?.id || ""}
                            disabled={disabled}
                            onChange={(e) => updateBlock({ profile_id: e.target.value })}
                          >
                            {plan.profiles.map((p) => (
                              <option key={p.id} value={p.id}>
                                {p.name}
                              </option>
                            ))}
                          </select>
                        </div>
                      </div>
                      <div className="steering-control">
                        <div className="workspace-section-heading">
                          <span className="label-with-tip">
                            <Label htmlFor="steering-balance">Steering balance</Label>
                            <UiTip copyKey="steering balance" />
                          </span>
                          <strong>{currentBlock?.bias ?? 50}% generative</strong>
                        </div>
                        <input
                          id="steering-balance"
                          type="range"
                          min={0}
                          max={100}
                          step={1}
                          value={currentBlock?.bias ?? 50}
                          disabled={disabled}
                          onChange={(e) => updateBlock({ bias: Number(e.target.value) })}
                        />
                        <div className="range-labels">
                          <span>Vegetative endpoint</span>
                          <span>Generative endpoint</span>
                        </div>
                      </div>
                      {!renderCurve &&
                        controller.room.display.options.planner_day_curve &&
                        profile &&
                        currentBlock && (
                          <PlannerDayCurve
                            controller={controller}
                            zoneId={zoneId}
                            parameters={interpolate(profile, currentBlock.bias, limits)}
                          />
                        )}
                    </section>
                    <section className="panel workspace-card">
                      <div className="workspace-section-heading">
                        <div>
                          <h2>Zone schedule blocks</h2>
                          <p className="muted">
                            Exact inclusive grow-day ranges. Editing a day or week splits its block
                            without changing neighboring days.
                          </p>
                        </div>
                        <Button
                          variant="outline"
                          disabled={disabled}
                          onClick={() => {
                            if (!zonePlan || !profile) return;
                            const start =
                              Math.max(0, ...zonePlan.schedule.map((b) => b.end_day)) + 1;
                            if (start <= 366) {
                              setDay(start);
                              setPlan({
                                ...plan,
                                zones: plan.zones.map((z) =>
                                  z.zone_id === zoneId
                                    ? {
                                        ...z,
                                        schedule: [
                                          ...z.schedule,
                                          {
                                            start_day: start,
                                            end_day: Math.min(start + 6, 366),
                                            profile_id: profile.id,
                                            bias: 50,
                                          },
                                        ],
                                      }
                                    : z,
                                ),
                              });
                            }
                          }}
                        >
                          <Plus size={16} />
                          Add week
                        </Button>
                      </div>
                      <div className="schedule-blocks">
                        {zonePlan?.schedule.map((block, i) => (
                          <button
                            key={i}
                            className={
                              day >= block.start_day && day <= block.end_day ? "selected" : ""
                            }
                            onClick={() => setDay(block.start_day)}
                          >
                            <strong>
                              Days {block.start_day}–{block.end_day}
                            </strong>
                            <span>
                              {plan.profiles.find((p) => p.id === block.profile_id)?.name} ·{" "}
                              {block.bias}% G
                            </span>
                          </button>
                        ))}
                      </div>
                    </section>
                  </>
                )}
                {tab === "profiles" && (
                  <section className="panel workspace-card">
                    <div className="workspace-section-heading">
                      <div>
                        <div className="label-with-tip">
                          <h2>Vegetative and generative endpoints</h2>
                          <UiTip copyKey="vegetative and generative endpoints" />
                        </div>
                        <p className="muted">
                          The slider blends between these values. Set appropriate targets for your
                          substrate, cultivar and grow stage.
                        </p>
                      </div>
                      <Button
                        variant="outline"
                        disabled={disabled || !profile}
                        onClick={() => {
                          if (!profile) return;
                          const id = "profile-" + Date.now().toString(36);
                          const copy = {
                            ...structuredClone(profile),
                            id,
                            name: profile.name + " copy",
                          };
                          setPlan({
                            ...plan,
                            profiles: [...plan.profiles, copy],
                            zones: plan.zones.map((z) =>
                              z.zone_id === zoneId
                                ? {
                                    ...z,
                                    schedule: replaceRange(z.schedule, {
                                      start_day: firstDay,
                                      end_day: lastDay,
                                      bias: 50,
                                      profile_id: id,
                                    }),
                                  }
                                : z,
                            ),
                          });
                        }}
                      >
                        <Copy size={16} />
                        Duplicate profile
                      </Button>
                    </div>
                    <div className="workspace-form-grid">
                      <div>
                        <span className="label-with-tip">
                          <Label htmlFor="profile-zone">Zone limits</Label>
                          <UiTip copyKey="zone limits" />
                        </span>
                        <select
                          id="profile-zone"
                          value={zoneId}
                          onChange={(e) => setZone(Number(e.target.value))}
                        >
                          {plan.zones.map((z) => (
                            <option key={z.zone_id} value={z.zone_id}>
                              {controller.room.zones.find((x) => x.id === z.zone_id)?.name ||
                                "Zone " + z.zone_id}
                            </option>
                          ))}
                        </select>
                      </div>
                      <div>
                        <span className="label-with-tip">
                          <Label htmlFor="profile-name">Profile name</Label>
                          <UiTip copyKey="profile name" />
                        </span>
                        <Input
                          id="profile-name"
                          value={profile?.name || ""}
                          disabled={disabled}
                          onChange={(e) =>
                            setPlan({
                              ...plan,
                              profiles: plan.profiles.map((p) =>
                                p.id === profile?.id ? { ...p, name: e.target.value } : p,
                              ),
                            })
                          }
                        />
                      </div>
                    </div>
                    <div className="profile-grid profile-heading">
                      <strong>Parameter</strong>
                      <strong>Vegetative</strong>
                      <strong>Generative</strong>
                    </div>
                    {Object.entries(limits).map(([key, limit]) => (
                      <div className="profile-grid" key={key}>
                        <div>
                          <strong>{parameterLabels[key] || key.replaceAll("_", " ")}</strong>
                          <p className="muted small">
                            {parameterHelp[key] || "Configured controller parameter."}
                          </p>
                          <small className="muted">
                            {limit.min}–{limit.max} {limit.unit}
                          </small>
                          {key === "field_capacity" && capacitySuggestion && (
                            <FieldSuggestionLine
                              suggestion={capacitySuggestion}
                              zoneName={liveZone?.name}
                              draftValue={capacityDraft}
                              unit={limit.unit}
                              action="for both endpoints"
                              disabled={
                                disabled ||
                                (profile?.vegetative[key] === capacityDraft &&
                                  profile?.generative[key] === capacityDraft)
                              }
                              onUse={(value) => curveEdit(key, value)}
                            />
                          )}
                        </div>
                        {(["vegetative", "generative"] as const).map((side) => (
                          <div key={side}>
                            <Label className="sr-only" htmlFor={side + "-" + key}>
                              {side + " " + (parameterLabels[key] || key)}
                            </Label>
                            <Input
                              id={side + "-" + key}
                              type="number"
                              min={limit.min}
                              max={limit.max}
                              step={limit.step || "any"}
                              disabled={disabled}
                              value={
                                Number.isFinite(profile?.[side][key]) ? profile![side][key] : ""
                              }
                              onChange={(e) =>
                                editProfile(
                                  side,
                                  key,
                                  e.target.value === "" ? NaN : Number(e.target.value),
                                )
                              }
                            />
                            <small className="muted">{limit.unit}</small>
                          </div>
                        ))}
                      </div>
                    ))}
                    {controller.room.display.options.planner_reference_rows && profile && (
                      <ReferenceRows
                        profile={profile}
                        disabled={disabled}
                        onChange={(reference) =>
                          setPlan({
                            ...plan,
                            profiles: plan.profiles.map((p) =>
                              p.id === profile.id ? withReference(p, reference) : p,
                            ),
                          })
                        }
                      />
                    )}
                    <div className="workspace-message">
                      New live profiles start from current setpoints at both ends. Changing pot size
                      does not choose crop targets. Demo endpoints are illustrative.
                    </div>
                  </section>
                )}
              </details>
            </>
          )}
        </div>
        <aside className="plan-side" aria-label="Presets">
          <PresetsPanel
            key={controller.roomId}
            controller={controller}
            roomId={controller.roomId}
            planName={plan?.name?.trim() || `${controller.room.room.name} plan`}
          />
        </aside>
      </div>
      <Dialog
        open={!!review}
        onOpenChange={(open) => {
          if (!open && !busy) setReview(null);
        }}
      >
        <DialogContent className="plan-review-dialog">
          <DialogHeader>
            <DialogTitle>
              {review === "save"
                ? "Review grow plan"
                : review === "activate"
                  ? "Arm this grow plan?"
                  : "Disarm this grow plan?"}
            </DialogTitle>
            <DialogDescription>
              {controller.room.room.name} only.{" "}
              {review === "save"
                ? "Saving stores a draft and does not change active irrigation."
                : review === "activate"
                  ? "The validated plan will become eligible at the next local lights-on boundary. It never enables pumps or the engine."
                  : "Active targets remain until the next lights-on boundary, then the controller returns to legacy setpoints."}
            </DialogDescription>
          </DialogHeader>
          {review === "save" && (
            <>
              <p>
                {plan?.zones.length} zone plans · {plan?.profiles.length} endpoint profiles ·
                revision {document?.revision}
              </p>
              <div className="plan-review-zones">
                {preview?.preview?.zones.map((z) => (
                  <div className="workspace-message" key={z.zone_id}>
                    <strong>
                      Zone {z.zone_id} · grow day {z.day} · {z.bias ?? "—"}% G
                    </strong>
                    {z.errors?.length ? (
                      <p>{z.errors.join(" ")}</p>
                    ) : (
                      <p>
                        VWC target {number(z.parameters.p1_target_vwc ?? null)}% · P2 trigger{" "}
                        {number(z.parameters.p2_vwc_threshold ?? null)}% · P2 EC{" "}
                        {number(z.parameters.ec_target_p2 ?? null)} mS/cm
                      </p>
                    )}
                    {z.hydraulics && (
                      <p>
                        First shot:{" "}
                        {number(z.hydraulics.shots.p1_initial_shot_size?.volume_l ?? null)} L ·{" "}
                        {number(
                          z.hydraulics.shots.p1_initial_shot_size?.capped_duration_s ?? null,
                          0,
                        )}{" "}
                        s after cap
                      </p>
                    )}
                  </div>
                ))}
              </div>
            </>
          )}
          {error && (
            <p role="alert" className="error-text">
              {error}
            </p>
          )}
          <DialogFooter>
            <Button variant="outline" disabled={busy} onClick={() => setReview(null)}>
              Back to editing
            </Button>
            <Button
              disabled={busy || !connected || (review === "save" && errors.length > 0)}
              data-agent-confirm={
                review === "save"
                  ? `Save grow plan draft for ${controller.room.room.name}`
                  : review === "activate"
                    ? `Arm grow plan for ${controller.room.room.name}`
                    : `Disarm grow plan for ${controller.room.room.name}`
              }
              onClick={() => void commit()}
            >
              {busy
                ? "Working…"
                : review === "save"
                  ? "Save draft"
                  : review === "activate"
                    ? "Arm for next lights-on"
                    : "Confirm disarm"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
