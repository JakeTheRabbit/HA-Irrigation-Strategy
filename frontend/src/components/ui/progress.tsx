import * as React from "react";
import {
  Progress as UiProgress,
  ProgressIndicator as UiProgressIndicator,
  ProgressTrack as UiProgressTrack,
} from "@ui-sdk/react/progress";
import { cn } from "@/lib/utils";
import "./progress.css";

function Progress({
  className,
  trackClassName,
  indicatorClassName,
  ...props
}: React.ComponentProps<typeof UiProgress> & {
  trackClassName?: string;
  indicatorClassName?: string;
}) {
  return (
    <UiProgress className={cn("ui-progress", className)} {...props}>
      <UiProgressTrack className={cn("ui-progress-track", trackClassName)}>
        <UiProgressIndicator className={cn("ui-progress-indicator", indicatorClassName)} />
      </UiProgressTrack>
    </UiProgress>
  );
}

export { Progress };
