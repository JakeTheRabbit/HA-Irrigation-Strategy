import { Minus, Plus } from "lucide-react";
import {
  NumberInput,
  NumberInputControl,
  NumberInputDecrement,
  NumberInputGroup,
  NumberInputIncrement,
} from "@ui-sdk/react/number-input";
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

  return (
    <NumberInput
      className="touch-stepper"
      value={valid ? num : null}
      min={min}
      max={max}
      step={step}
      disabled={disabled}
      onValueChange={(next) => {
        if (next === null) {
          onChange("");
          return;
        }
        onChange(String(Number(next.toFixed(digits))));
      }}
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
      <NumberInputGroup className="touch-stepper-controls">
        <NumberInputDecrement
          className="touch-stepper-btn"
          aria-label={`Decrease ${label}`}
        >
          <Minus size={16} aria-hidden="true" />
        </NumberInputDecrement>
        <div className="touch-stepper-input-wrap">
          <NumberInputControl
            id={id}
            title={title}
            placeholder={placeholder}
            aria-label={compact ? label : undefined}
            aria-invalid={ariaInvalid ?? Boolean(error)}
            aria-describedby={ariaDescribedBy}
          />
          {unit && <span className="touch-stepper-unit">{unit}</span>}
        </div>
        <NumberInputIncrement
          className="touch-stepper-btn"
          aria-label={`Increase ${label}`}
        >
          <Plus size={16} aria-hidden="true" />
        </NumberInputIncrement>
      </NumberInputGroup>
      {error && (
        <p className="touch-stepper-error" role="alert">
          {error}
        </p>
      )}
    </NumberInput>
  );
}
