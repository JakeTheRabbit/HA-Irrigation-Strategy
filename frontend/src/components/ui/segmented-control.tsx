import * as React from "react";
import {
  SegmentedControl as UiSegmentedControl,
  SegmentedControlIndicator as UiSegmentedControlIndicator,
  SegmentedControlItem as UiSegmentedControlItem,
} from "@ui-sdk/react/segmented-control";
import { cn } from "@/lib/utils";
import "./segmented-control.css";

function SegmentedControl({
  className,
  children,
  ...props
}: Omit<React.ComponentProps<typeof UiSegmentedControl>, "children"> & {
  children?: React.ReactNode;
}) {
  return (
    <UiSegmentedControl className={cn("ui-seg", className)} {...props}>
      <UiSegmentedControlIndicator className="ui-seg-indicator" />
      {children}
    </UiSegmentedControl>
  );
}

function SegmentedControlItem({
  className,
  ...props
}: React.ComponentProps<typeof UiSegmentedControlItem>) {
  return <UiSegmentedControlItem className={cn("ui-seg-item", className)} {...props} />;
}

export { SegmentedControl, SegmentedControlItem };
