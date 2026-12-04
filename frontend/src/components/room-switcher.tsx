import { useState } from "react";
import { Check, ChevronsUpDown, LayoutGrid } from "lucide-react";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { facilityRooms } from "@/lib/facility";
import { openAlerts } from "@/lib/open-alerts";
import { roomStatus } from "@/lib/model";
import type { Controller } from "@/lib/types";
import "./room-switcher.css";

/** Compact Linear/Vercel-style room switcher at the top of the sidebar.
 * Replaces the sprawling bottom room+zone tree with one clean @ui-sdk/react/popover selector. */
export function RoomSwitcher({
  controller,
  allRooms,
  openRoom,
  openAllRooms,
}: {
  controller: Controller;
  allRooms: boolean;
  openRoom: (roomId: string) => void;
  openAllRooms: () => void;
}) {
  const [open, setOpen] = useState(false);
  const now = Date.now();
  const rooms = facilityRooms(controller.states, controller.rooms);
  const alerts = openAlerts(controller);
  const current = controller.roomId
    ? controller.rooms.find((r) => r.id === controller.roomId)
    : undefined;
  const currentStatus = current ? roomStatus(controller.states, current, now) : null;

  if (!controller.rooms.length) return null;

  return (
    <div className="room-switcher-wrap">
      <Popover open={open} onOpenChange={setOpen}>
        <PopoverTrigger
          className="room-switcher-trigger"
          data-sidebar-room-switcher
          data-room={current?.id ?? ""}
          aria-label={allRooms ? "Switch room (viewing all rooms)" : `Switch room (current: ${current?.name ?? "Room"})`}
        >
          <span
            className="room-switcher-dot"
            data-tone={allRooms ? "all" : (currentStatus?.tone ?? "holding")}
            aria-hidden="true"
          />
          <span className="room-switcher-label">
            <strong>{allRooms ? "All rooms" : (current?.name ?? "Room")}</strong>
            <small>
              {allRooms
                ? `${controller.rooms.length} rooms`
                : (currentStatus?.text ?? "Ready")}
            </small>
          </span>
          <ChevronsUpDown size={15} className="room-switcher-caret" aria-hidden="true" />
        </PopoverTrigger>
        <PopoverContent
          className="room-switcher-menu"
          side="bottom"
          align="start"
          sideOffset={6}
        >
          {controller.rooms.length > 1 && (
            <button
              type="button"
              className="room-switcher-item"
              data-selected={allRooms || undefined}
              onClick={() => {
                setOpen(false);
                openAllRooms();
              }}
            >
              <LayoutGrid size={15} className="room-switcher-icon" aria-hidden="true" />
              <span className="room-switcher-item-text">
                <strong>All rooms</strong>
                <small>Facility overview</small>
              </span>
              {allRooms && <Check size={15} className="room-switcher-check" aria-hidden="true" />}
            </button>
          )}
          {controller.rooms.length > 1 && <div className="room-switcher-sep" role="separator" />}
          {rooms.map(({ room, view }) => {
            const st = roomStatus(controller.states, room, now);
            const selected = !allRooms && room.id === controller.roomId;
            const alertCount = alerts.filter((a) => a.roomId === room.id).length;
            return (
              <button
                key={room.id}
                type="button"
                className="room-switcher-item"
                data-room={room.id}
                data-selected={selected || undefined}
                onClick={() => {
                  setOpen(false);
                  openRoom(room.id);
                }}
              >
                <span className="room-switcher-dot" data-tone={st.tone} aria-hidden="true" />
                <span className="room-switcher-item-text">
                  <strong>{room.name}</strong>
                  <small>
                    {st.text}
                    {view.zones.length ? ` · ${view.zones.length} zones` : ""}
                  </small>
                </span>
                {alertCount > 0 && (
                  <span className="room-switcher-badge" aria-label={`${alertCount} alerts`}>
                    {alertCount}
                  </span>
                )}
                {selected && <Check size={15} className="room-switcher-check" aria-hidden="true" />}
              </button>
            );
          })}
        </PopoverContent>
      </Popover>
    </div>
  );
}
