import { Minus, Plus } from "lucide-react";
import "./touch-stepper.css";

function decimalsOf(step: number): number {
  const s = String(step);
  const dot = s.indexOf(".");
  return dot >= 0 ? s.length - dot - 1 : 0;
}

export function TouchStepper({
  id,
  label,
  help,
  value,
  unit,
  min,
  max,
  step,
  disabled = false,
  changed = false,
  compact = false,
  error,
  title,
  placeholder,
  ariaInvalid,
  ariaDescribedBy,
  onChange,
}: {
  id: string;
  label: string;
  help?: string;
  value: string;
  unit?: string;
  min: number;
  max: number;
  step: number;
  disabled?: boolean;
  changed?: boolean;
  compact?: boolean;
  error?: string;
  title?: string;
  placeholder?: string;
  ariaInvalid?: boolean;
  ariaDescribedBy?: string;
  onChange: (next: string) => void;
}) {
  const num = Number(value);
  const valid = value.trim() !== "" && Number.isFinite(num);
  const digits = decimalsOf(step);
  const bump = (dir: -1 | 1) => {
    const base = valid ? num : min;
    const raw = Math.min(max, Math.max(min, base + dir * step));
    const aligned = min + Math.round((raw - min) / step) * step;
    const clamped = Math.min(max, Math.max(min, Number(aligned.toFixed(digits))));
    onChange(String(clamped));
  };

  return (
    <div
      className="touch-stepper"
      data-compact={compact || undefined}
      data-changed={changed || undefined}
      data-invalid={error || ariaInvalid ? "" : undefined}
      data-disabled={disabled || undefined}
    >
      {!compact && (
        <div className="touch-stepper-meta">
          <label htmlFor={id} className="touch-stepper-label">
            {label}
          </label>
          {help && <p className="touch-stepper-help">{help}</p>}
        </div>
      )}
      <div className="touch-stepper-controls">
        <button
          type="button"
          className="touch-stepper-btn"
          aria-label={`Decrease ${label}`}
          disabled={disabled || (valid && num <= min + 1e-9)}
          onClick={() => bump(-1)}
        >
          <Minus size={16} aria-hidden="true" />
        </button>
        <div className="touch-stepper-input-wrap">
          <input
            id={id}
            type="number"
            inputMode="decimal"
            min={min}
            max={max}
            step={step}
            title={title}
            placeholder={placeholder}
            aria-invalid={ariaInvalid ?? Boolean(error)}
            aria-describedby={ariaDescribedBy}
            disabled={disabled}
            value={value}
            onChange={(event) => onChange(event.target.value)}
          />
          {unit && <span className="touch-stepper-unit">{unit}</span>}
        </div>
        <button
          type="button"
          className="touch-stepper-btn"
          aria-label={`Increase ${label}`}
          disabled={disabled || (valid && num >= max - 1e-9)}
          onClick={() => bump(1)}
        >
          <Plus size={16} aria-hidden="true" />
        </button>
      </div>
      {error && (
        <p className="touch-stepper-error" role="alert">
          {error}
        </p>
      )}
    </div>
  );
}
