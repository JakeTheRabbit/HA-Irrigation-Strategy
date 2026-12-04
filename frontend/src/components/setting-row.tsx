import { Fragment } from "react";
import { TriangleAlert } from "lucide-react";
import { Input } from "@/components/ui/input";
import { number } from "@/components/dashboard";
import { AutoBadge } from "@/components/room-controls";
import { FieldSuggestionLine, type SensorContextData } from "@/components/sensor-context";
import { SettingHelp } from "@/components/setting-help";
import { SettingHistory } from "@/components/setting-history";
import { TouchStepper } from "@/components/touch-stepper";
import { validateSetpoint } from "@/lib/setpoint-preview";
import { fieldHint, setpointMetric, setpointParam, suggestedDraft } from "@/lib/sensor-context";
import { settingWords, type SettingDetail } from "@/lib/setting-words";
import type { Controller, Setting } from "@/lib/types";
import { useNarrow } from "@/lib/use-narrow";
import "./setting-row.css";

/** A setting's "?": its full help where there is one, else its one line. */
function helpFor(setting: Setting, param: string | null): SettingDetail | null {
  const words = param ? settingWords(param) : undefined;
  if (words?.detail) return words.detail;
  const what = words?.help || setting.description;
  return what ? { what, when: "" } : null;
}

/** One controller setting as a table row: its name and "?", its input, and the AI assistant's range or Auto
 * where either moves it; under it, only what matters while editing it (the value now, an error,
 * what the probe recorded, a suggestion or a warning). Inputs keep the `setting-<entity id>` id. */
export function SettingRow({
  setting,
  label,
  unit,
  draft,
  prefix,
  sensor,
  learnedPeak,
  chip,
  auto,
  readOnly,
  disabled,
  other,
  controller,
  onEdit,
}: {
  setting: Setting;
  label: string;
  unit: string;
  draft?: { value: string; original: number | string | null };
  prefix: string;
  /** The recorded probe behaviour behind the hints; none without. */
  sensor?: SensorContextData | null;
  learnedPeak?: number | null;
  chip?: string | null;
  auto?: boolean;
  /** Shown, not edited: an armed grow plan owns it. */
  readOnly?: boolean;
  disabled: boolean;
  /** The other steering mode's value, muted in its own column; undefined for a table without one. */
  other?: string | null;
  /** With it, the clock beside the name shows the setting's last changes. */
  controller?: Controller;
  onEdit: (setting: Setting, value: string) => void;
}) {
  const narrow = useNarrow(720);
  const error = draft ? validateSetpoint(setting, draft.value) : "";
  const stale = draft && draft.original !== setting.value;
  const param = setpointParam(setting.entityId, prefix);
  const metric = param ? setpointMetric(param) : null;
  const typed = !draft
    ? setting.value
    : draft.value.trim() && Number.isFinite(Number(draft.value))
      ? Number(draft.value)
      : null;
  const hint =
    sensor && param && metric
      ? fieldHint(param, typed, sensor[metric].stats, sensor.hours, learnedPeak)
      : null;
  const suggested = hint?.suggestion ? suggestedDraft(hint.suggestion.value, setting) : null;
  const help = helpFor(setting, param);
  const note =
    error ||
    (stale
      ? `The controller now reports ${number(setting.value)}. Review before applying.`
      : draft
        ? `Currently ${number(setting.value)} ${unit}`
        : "");
  const context = draft || hint?.suggestion || hint?.warning;
  return (
    <Fragment>
      <tr className={draft ? "is-draft" : undefined} data-setting={param ?? undefined} data-setting-row>
        <th scope="row">
          <label htmlFor={`setting-${setting.entityId}`}>{label}</label>
          {help && param && <SettingHelp label={label} param={param} detail={help} />}
          {controller && <SettingHistory controller={controller} entityId={setting.entityId} />}
          {draft && <span className="draft-dot" title="Unsaved draft" />}
        </th>
        <td className="targets-input">
          {readOnly ? (
            <>
              <strong>{number(setting.value)}</strong>
              <span className="targets-unit">{unit}</span>
            </>
          ) : narrow ? (
            <TouchStepper
              compact
              id={`setting-${setting.entityId}`}
              label={label}
              value={String(draft?.value ?? setting.value ?? "")}
              unit={unit}
              min={setting.min}
              max={setting.max}
              step={setting.step}
              disabled={disabled}
              changed={Boolean(draft)}
              title={`Allowed ${setting.min}–${setting.max}${setting.unit ? ` ${setting.unit}` : ""}, in steps of ${setting.step}`}
              placeholder={setting.value === null ? "Unavailable" : undefined}
              ariaInvalid={Boolean(error)}
              ariaDescribedBy={context ? `note-${setting.entityId}` : undefined}
              onChange={(next) => onEdit(setting, next)}
            />
          ) : (
            <>
              <Input
                id={`setting-${setting.entityId}`}
                type="number"
                min={setting.min}
                max={setting.max}
                step={setting.step}
                title={`Allowed ${setting.min}–${setting.max}${setting.unit ? ` ${setting.unit}` : ""}, in steps of ${setting.step}`}
                value={draft?.value ?? setting.value ?? ""}
                placeholder={setting.value === null ? "Unavailable" : undefined}
                aria-invalid={Boolean(error)}
                aria-describedby={context ? `note-${setting.entityId}` : undefined}
                disabled={disabled}
                onChange={(event) => onEdit(setting, event.target.value)}
              />
              <span className="targets-unit">{unit}</span>
            </>
          )}
        </td>
        {other !== undefined && (
          <td className="targets-other" data-same={other === null || undefined}>
            {other ?? "same"}
          </td>
        )}
        <td className="targets-chip">
          {chip && <span className="jev-chip">{chip}</span>}
          {auto && <AutoBadge />}
        </td>
      </tr>
      {context && (
        <tr className="targets-note" id={`note-${setting.entityId}`}>
          <td colSpan={other === undefined ? 3 : 4}>
            {note && <p className={error ? "field-error" : undefined}>{note}</p>}
            {auto && draft && (
              <p className="setting-auto-hint">
                Managed automatically: a manual edit is overwritten.
              </p>
            )}
            {draft && hint?.text && (
              <p>
                {setting.zoneId === undefined && sensor ? `${sensor.zoneName} probe · ` : ""}
                {hint.text}
              </p>
            )}
            {hint?.suggestion && (
              <FieldSuggestionLine
                suggestion={hint.suggestion}
                zoneName={setting.zoneId === undefined ? sensor?.zoneName : undefined}
                draftValue={suggested}
                unit={setting.unit}
                action="in draft"
                disabled={disabled || typed === suggested}
                onUse={(value) => onEdit(setting, String(value))}
              />
            )}
            {hint?.warning && (
              <p className="setting-advisory">
                <TriangleAlert size={13} aria-hidden="true" />
                <span>
                  {hint.warning[0].toUpperCase() + hint.warning.slice(1)}. Advisory only; you can
                  still save this value.
                </span>
              </p>
            )}
          </td>
        </tr>
      )}
    </Fragment>
  );
}
