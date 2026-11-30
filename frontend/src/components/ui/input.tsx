import * as React from "react";
import { Input as UiInput } from "@ui-sdk/react/input";
import { cn } from "@/lib/utils";

type InputProps = Omit<React.ComponentProps<"input">, "value" | "defaultValue"> & {
  value?: string | number | readonly string[];
  defaultValue?: string | number | readonly string[];
  onValueChange?: (value: string) => void;
};

function Input({ className, type, value, defaultValue, onValueChange, onChange, ...props }: InputProps) {
  const strValue = value === undefined ? undefined : Array.isArray(value) ? value.join(",") : String(value);
  const strDefault =
    defaultValue === undefined
      ? undefined
      : Array.isArray(defaultValue)
        ? defaultValue.join(",")
        : String(defaultValue);

  return (
    <UiInput
      type={type}
      value={strValue}
      defaultValue={strDefault}
      onValueChange={
        onValueChange || onChange
          ? (next) => {
              onValueChange?.(next);
            }
          : undefined
      }
      onChange={onChange}
      className={cn(
        "h-9 w-full min-w-0 rounded-md border border-input bg-transparent px-3 py-1 text-base shadow-xs transition-[color,box-shadow] outline-none selection:bg-primary selection:text-primary-foreground file:inline-flex file:h-7 file:border-0 file:bg-transparent file:text-sm file:font-medium file:text-foreground placeholder:text-muted-foreground disabled:pointer-events-none disabled:cursor-not-allowed disabled:opacity-50 md:text-sm dark:bg-input/30",
        "focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50",
        "aria-invalid:border-destructive aria-invalid:ring-destructive/20 dark:aria-invalid:ring-destructive/40",
        className,
      )}
      {...props}
    />
  );
}

export { Input };
