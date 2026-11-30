import * as React from "react";
import {
  Popover as UiPopover,
  PopoverArrow,
  PopoverClose as UiPopoverClose,
  PopoverContent as UiPopoverContent,
  PopoverDescription,
  PopoverTitle,
  PopoverTrigger as UiPopoverTrigger,
  type PopoverContentProps,
  type PopoverProps,
} from "@ui-sdk/react/popover";

function Popover(props: PopoverProps) {
  return <UiPopover {...props} />;
}

function PopoverTrigger({
  asChild = false,
  children,
  ...props
}: React.ComponentProps<typeof UiPopoverTrigger> & { asChild?: boolean }) {
  if (asChild && React.isValidElement(children)) {
    const child = children as React.ReactElement<{ children?: React.ReactNode }>;
    return (
      <UiPopoverTrigger render={React.cloneElement(child, undefined, undefined)} {...props}>
        {child.props.children}
      </UiPopoverTrigger>
    );
  }
  return <UiPopoverTrigger {...props}>{children}</UiPopoverTrigger>;
}

function PopoverContent({
  className,
  sideOffset = 6,
  collisionPadding = 12,
  ...props
}: Omit<React.ComponentProps<"div">, "content"> & PopoverContentProps) {
  return (
    <UiPopoverContent
      sideOffset={sideOffset}
      collisionPadding={collisionPadding}
      className={className}
      {...props}
    />
  );
}

function PopoverClose({
  asChild = false,
  children,
  ...props
}: React.ComponentProps<typeof UiPopoverClose> & { asChild?: boolean }) {
  if (asChild && React.isValidElement(children)) {
    const child = children as React.ReactElement<{ children?: React.ReactNode }>;
    return (
      <UiPopoverClose render={React.cloneElement(child, undefined, undefined)} {...props}>
        {child.props.children}
      </UiPopoverClose>
    );
  }
  return <UiPopoverClose {...props}>{children}</UiPopoverClose>;
}

export {
  Popover,
  PopoverArrow,
  PopoverClose,
  PopoverContent,
  PopoverDescription,
  PopoverTitle,
  PopoverTrigger,
};
