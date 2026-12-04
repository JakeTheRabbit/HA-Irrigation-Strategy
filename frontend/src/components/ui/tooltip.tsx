import * as React from "react";
import {
  Tooltip as UiTooltip,
  TooltipArrow,
  TooltipContent as UiTooltipContent,
  TooltipTrigger as UiTooltipTrigger,
  type TooltipContentProps,
  type TooltipProps,
} from "@ui-sdk/react/tooltip";
import { cn } from "@/lib/utils";

function TooltipProvider({
  children,
}: {
  delayDuration?: number;
  children?: React.ReactNode;
}) {
  return <>{children}</>;
}

function Tooltip(props: TooltipProps) {
  return <UiTooltip {...props} />;
}

function TooltipTrigger({
  asChild = false,
  children,
  ...props
}: React.ComponentProps<typeof UiTooltipTrigger> & { asChild?: boolean }) {
  if (asChild && React.isValidElement(children)) {
    const child = children as React.ReactElement<{ children?: React.ReactNode }>;
    return (
      <UiTooltipTrigger render={React.cloneElement(child, undefined, undefined)} {...props}>
        {child.props.children}
      </UiTooltipTrigger>
    );
  }
  return <UiTooltipTrigger {...props}>{children}</UiTooltipTrigger>;
}

function TooltipContent({
  className,
  sideOffset = 4,
  children,
  ...props
}: Omit<React.ComponentProps<"div">, "content"> & TooltipContentProps) {
  return (
    <UiTooltipContent
      sideOffset={sideOffset}
      className={cn(
        "z-50 w-fit rounded-md bg-foreground px-3 py-1.5 text-xs text-balance text-background shadow-md",
        className,
      )}
      {...props}
    >
      {children}
      <TooltipArrow className="z-50 size-2.5 rotate-45 rounded-[2px] bg-foreground fill-foreground" />
    </UiTooltipContent>
  );
}

export { Tooltip, TooltipTrigger, TooltipContent, TooltipProvider };
