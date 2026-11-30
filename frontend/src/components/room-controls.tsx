import { useState } from "react";
import { Droplets, OctagonX, Power, ShieldCheck, ShieldOff, Sparkles } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet";
import { ReviewDialog, Status } from "@/components/dashboard";
import { UiTip } from "@/components/info-tip";
import { useNarrow } from "@/lib/use-narrow";
import { UI_COPY } from "@/lib/ste-copy";
import { allZones, allZonesChanges } from "@/lib/all-zones";
import {
  autoFrozenReason,
  autoHoldText,
  autoStateLabel,
  autoStatusText,
  type AutoSetpointStatus,
} from "@/lib/auto-setpoints";
import type { Controller } from "@/lib/types";
import "./room-controls.css";

const writable = (controller: Controller, entityId: string | null) =>
  !!entityId &&
  ["on", "off"].includes(controller.states[entityId]?.state ?? "") &&
  ["live", "demo"].includes(controller.connection);

/** The confirmation for switching the room on or off, wherever the switch is offered. */
function RoomDialog({
  controller,
  open,
  onOpenChange,
}: {
  controller: Controller;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const { room } = controller;
  if (!room.roomActiveEntity) return null;
  const on = room.roomActive;
  const name = room.room.name;
  return (
    <ReviewDialog
      open={open}
      onOpenChange={onOpenChange}
      controller={controller}
      title={on ? `Switch ${name} off?` : `Switch ${name} on?`}
      items={[
        {
          change: { entityId: room.roomActiveEntity, value: !on },
          label: `${name} room status`,
          before: on ? "On" : "Off",
          after: on ? "Off" : "On",
        },
      ]}
      note={
        on
          ? `Set ${name} to off only when no plants are in it. Off: the controller does not water the room and sends no alerts for it.`
          : "On within one day: the room continues from where it stopped. On after more than one day: the counters and the phase data reset."
      }
    />
  );
}

/** The confirmation for switching the room's watering (its engine switch) on or off. */
function WateringDialog({
  controller,
  open,
  onOpenChange,
}: {
  controller: Controller;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const { engine, room } = controller.room;
  return (
    <ReviewDialog
      open={open}
      onOpenChange={onOpenChange}
      controller={controller}
      title="Review the kill switch"
      items={
        engine.entityId
          ? [
              {
                change: { entityId: engine.entityId, value: !engine.enabled },
                label: `${room.name} watering`,
                before: engine.enabled ? "On" : "Off",
                after: engine.enabled ? "Off" : "On",
              },
            ]
          : []
      }
      note={UI_COPY["review watering"].impact}
      warning={UI_COPY["review watering"].warning}
      caution={UI_COPY["review watering"].caution}
    />
  );
}

/** Room On/Off. Hidden when the controller has no room switch (the room is then on).
 * Writes go through the shared review dialog: turn_on/turn_off, then readback. */
export function RoomPower({
  controller,
  showStatus = true,
}: {
  controller: Controller;
  showStatus?: boolean;
}) {
  const [review, setReview] = useState(false);
  const { room } = controller;
  if (!room.roomActiveEntity) return null;
  const on = room.roomActive;
  return (
    <>
      <div className="room-power" role="group" aria-label={`${room.room.name} on or off`}>
        {showStatus && <Status enabled={on ? true : null} label={on ? "Room on" : "Room off"} />}
        <Button
          variant="outline"
          size="sm"
          disabled={!writable(controller, room.roomActiveEntity)}
          onClick={() => setReview(true)}
        >
          <Power size={15} />
          {on ? "Switch room off…" : "Switch room on…"}
        </Button>
      </div>
      <RoomDialog controller={controller} open={review} onOpenChange={setReview} />
    </>
  );
}

/** Watering On/Off: the room's engine switch, with its state. */
export function WateringPower({ controller }: { controller: Controller }) {
  const [review, setReview] = useState(false);
  const { engine } = controller.room;
  return (
    <>
      <div className="split-row">
        <Status
          enabled={engine.enabled}
          label={
            engine.enabled === true
              ? "Watering on"
              : engine.enabled === false
                ? "Watering off"
                : undefined
          }
        />
        <Button
          variant="outline"
          disabled={
            !engine.entityId ||
            engine.enabled === null ||
            !["live", "demo"].includes(controller.connection)
          }
          onClick={() => setReview(true)}
        >
          {engine.enabled ? "Switch watering off…" : "Switch watering on…"}
        </Button>
      </div>
      <WateringDialog controller={controller} open={review} onOpenChange={setReview} />
    </>
  );
}

/** The selected room's two safety switches, in the header of every page: its watering and the
 * room itself, each through the same confirmation as in Settings. On a phone, icons with a dot. */
export function SafetySwitches({ controller }: { controller: Controller }) {
  const [review, setReview] = useState<"watering" | "stop" | null>(null);
  const [sheetOpen, setSheetOpen] = useState(false);
  const phone = useNarrow(720);
  const { room } = controller;
  if (!controller.roomId) return null;
  const watering = room.engine.enabled;
  const wateringState = watering === true ? "on" : watering === false ? "off" : "unknown";
  const wateringWords =
    watering === true ? "Watering on" : watering === false ? "Watering off" : "Watering unknown";
  const wateringDisabled =
    !room.engine.entityId ||
    watering === null ||
    !["live", "demo"].includes(controller.connection);
  const stopDisabled = !["live", "demo"].includes(controller.connection);

  const openReview = (kind: "watering" | "stop") => {
    setSheetOpen(false);
    setReview(kind);
  };

  return (
    <div className="safety-switches" role="group" aria-label={`${room.room.name} safety switches`}>
      {phone ? (
        <>
          <button
            type="button"
            className="safety-mobile-pill"
            data-safety-mobile-trigger
            data-state={wateringState}
            aria-label={`${room.room.name} safety controls (${wateringWords})`}
            onClick={() => setSheetOpen(true)}
          >
            {watering === false ? (
              <ShieldOff size={15} aria-hidden="true" />
            ) : (
              <ShieldCheck size={15} aria-hidden="true" />
            )}
            <span className="safety-switch-dot" aria-hidden="true" />
            <span>{watering === true ? "On" : watering === false ? "Off" : "Safety"}</span>
          </button>
          <Sheet side="bottom" open={sheetOpen} onOpenChange={setSheetOpen}>
            <SheetContent side="bottom" className="mobile-bottom-sheet safety-sheet" data-safety-sheet>
              <SheetHeader>
                <SheetTitle>{room.room.name} safety controls</SheetTitle>
                <SheetDescription>
                  Watering is currently <strong>{watering === true ? "on" : watering === false ? "off" : "unavailable"}</strong>.
                  Every change asks for confirmation before touching hardware.
                </SheetDescription>
              </SheetHeader>
              <div className="safety-sheet-actions">
                <Button
                  variant="outline"
                  id="config-engine"
                  className="safety-sheet-btn"
                  data-safety="watering"
                  data-state={wateringState}
                  data-agent-confirm={`Change watering kill switch for ${room.room.name}`}
                  disabled={wateringDisabled}
                  onClick={() => openReview("watering")}
                >
                  <Droplets size={18} aria-hidden="true" />
                  <span>
                    {watering === true
                      ? `Pause watering (${room.room.name})`
                      : watering === false
                        ? `Turn watering on (${room.room.name})`
                        : "Watering switch unavailable"}
                  </span>
                </Button>
                <Button
                  variant="destructive"
                  className="safety-sheet-btn"
                  data-safety="stop-all"
                  data-agent-confirm={`Stop all pumps and valves in ${room.room.name}`}
                  disabled={stopDisabled}
                  onClick={() => openReview("stop")}
                >
                  <OctagonX size={18} aria-hidden="true" />
                  <span>Emergency stop — {room.room.name}</span>
                </Button>
              </div>
            </SheetContent>
          </Sheet>
        </>
      ) : (
        <>
          <Button
            variant="ghost"
            size="sm"
            id="config-engine"
            className="safety-switch"
            data-safety="watering"
            data-state={wateringState}
            data-agent-confirm={`Change watering kill switch for ${room.room.name}`}
            aria-label={
              watering === null
                ? `${wateringWords}: the switch is unavailable`
                : `${wateringWords}: ${watering ? "switch watering off…" : "switch watering on…"}`
            }
            title={
              watering === null
                ? "This room's watering switch is missing or unavailable in Home Assistant."
                : watering
                  ? "The controller can water this room. Set the switch to off, and the controller gives no shots."
                  : "The controller opens no valve in this room. Set the switch to on, and the controller can water again."
            }
            disabled={wateringDisabled}
            onClick={() => setReview("watering")}
          >
            <Droplets size={15} aria-hidden="true" />
            <span className="safety-switch-dot" aria-hidden="true" />
            <span className="safety-switch-text">
              {wateringWords}
              <span className="safety-switch-room">: {room.room.name}</span>
            </span>
          </Button>
          <Button
            variant="ghost"
            size="sm"
            className="safety-switch"
            data-safety="stop-all"
            data-agent-confirm={`Stop all pumps and valves in ${room.room.name}`}
            aria-label={`Stop ${room.room.name}: all water in this room…`}
            title="Sets the kill switch to off, then every pump and valve of this room to off. Works when the controller app is stopped."
            disabled={stopDisabled}
            onClick={() => setReview("stop")}
          >
            <OctagonX size={15} aria-hidden="true" />
            <span className="safety-switch-text">Stop {room.room.name}</span>
          </Button>
        </>
      )}
      <ReviewDialog
        open={review === "stop"}
        onOpenChange={(open) => setReview(open ? "stop" : null)}
        controller={controller}
        title={`Stop all water in ${room.room.name}?`}
        items={
          room.engine.entityId
            ? [
                {
                  change: { entityId: room.engine.entityId, value: false },
                  label: `${room.room.name} watering`,
                  before: watering === false ? "Off" : "On",
                  after: "Off",
                },
              ]
            : []
        }
        note="The kill switch goes to off first. Then the pump, the main-line valve, the waste valve and every zone valve of this room go to off, and each one is read back. Nothing is switched on. To water again, set the watering switch to on."
        caution="CAUTION: A pump that this room shares with another room or with the batch tank also stops."
        run={async () => {
          const result = await controller.operator<{ still_on?: string[] }>("stop_all", {
            room_id: "room:" + controller.room.room.prefix,
          });
          if (result?.still_on?.length)
            throw new Error(`Still not off: ${result.still_on.join(", ")}. Stop them by hand now.`);
        }}
      />
      <WateringDialog
        controller={controller}
        open={review === "watering"}
        onOpenChange={(open) => setReview(open ? "watering" : null)}
      />
    </div>
  );
}

/** Every zone of the room at once, in the zones' heading, as Home Assistant's entities card has
 * its header toggle: on while any zone is on. Switching it reviews switching every zone the same
 * way, a zone paused on purpose included; each zone keeps its own switch in its details. */
export function AllZonesSwitch({ controller }: { controller: Controller }) {
  const { zones } = controller.room;
  const state = allZones(zones);
  const enable = state.checked === false;
  const items = allZonesChanges(zones, enable);
  const connected = ["live", "demo"].includes(controller.connection);
  // The review keeps what it was opened with: its own writes move the zones under it.
  const [review, setReview] = useState(false);
  const [opened, setOpened] = useState({ enable, items });
  return (
    <span className="all-zones" data-all-zones={state.checked ?? "unknown"}>
      <span className="all-zones-count">
        {state.checked === null ? "Zones unavailable" : `${state.on} of ${state.known} zones on`}
      </span>
      <button
        type="button"
        role="switch"
        className="switch"
        aria-checked={state.checked === true}
        aria-label={`Every zone in ${controller.room.room.name}`}
        disabled={!connected || !items.length}
        onClick={() => {
          setOpened({ enable, items });
          setReview(true);
        }}
      >
        <span className="switch-thumb" aria-hidden="true" />
      </button>
      <UiTip copyKey="every zone in {x}" values={[controller.room.room.name]} />
      <ReviewDialog
        open={review}
        onOpenChange={setReview}
        controller={controller}
        title={opened.enable ? "Switch every zone on" : "Pause every zone"}
        items={opened.items}
        note={
          opened.enable
            ? "Every zone is switched on, including any you had paused. The controller waters them from its next check."
            : "Paused, a zone gets no water, not even a rescue shot. Switch them back on here, or one at a time from each zone."
        }
      />
    </span>
  );
}

/** Calm reminder that the selected room is off. */
export function RoomOffBanner({ controller }: { controller: Controller }) {
  if (!controller.roomId || controller.room.roomActive) return null;
  return (
    <div className="room-off-banner" role="status">
      <Power size={18} aria-hidden="true" />
      <div>
        <strong>Room off – no shots, no alerts</strong>
        <p>
          No plants are in {controller.room.room.name}. The dashboard still shows the readings, but
          the controller does not water this room or send alerts for it.
        </p>
      </div>
      <a href="#/equipment/setup?feature=room_active">Manage room in use</a>
    </div>
  );
}

/** Room-level Auto setpoints On/Off. Hidden when the controller has no such switch. With the AI assistant's
 * Setpoints judge on the room, the switch is what lets the AI assistant move each zone's P2 shot size and
 * re-water point, and it says so. */
export function AutoSetpointsControl({
  controller,
  jevManaged = false,
}: {
  controller: Controller;
  /** The AI assistant's Setpoints judge runs on this room (a zone's AI assistant sensor says it manages its setpoints). */
  jevManaged?: boolean;
}) {
  const [review, setReview] = useState(false);
  const { entityId, enabled } = controller.room.autoSetpoints;
  if (!entityId) return null;
  const name = controller.room.room.name;
  const what = jevManaged ? "AI assistant: P2 shot size, re-water point" : "Auto setpoints";
  return (
    <>
      <div
        id="config-auto_setpoints"
        className="room-power"
        role="group"
        aria-label={`${name} auto setpoints`}
      >
        <Status
          enabled={enabled === true ? true : null}
          label={
            jevManaged
              ? enabled === true
                ? what
                : enabled === false
                  ? "The AI assistant does not change the setpoints"
                  : "AI assistant setpoints unavailable"
              : enabled === true
                ? "Auto setpoints on"
                : enabled === false
                  ? "Auto setpoints off"
                  : "Auto setpoints unavailable"
          }
        />
        <Button
          variant="outline"
          size="sm"
          disabled={!writable(controller, entityId)}
          onClick={() => setReview(true)}
        >
          <Sparkles size={15} />
          {enabled ? "Turn auto off…" : "Turn auto on…"}
        </Button>
      </div>
      <ReviewDialog
        open={review}
        onOpenChange={setReview}
        controller={controller}
        title={enabled ? "Turn auto setpoints off?" : "Turn auto setpoints on?"}
        items={[
          {
            change: { entityId, value: !enabled },
            label: `${name} auto setpoints`,
            before: enabled ? "On" : "Off",
            after: enabled ? "Off" : "On",
          },
        ]}
        note={
          jevManaged
            ? enabled
              ? "The controller continues to give every shot. The AI assistant stops changes to the P2 shot size and the re-water point of each zone. They keep their current values until you change them."
              : "The controller continues to give every shot. The AI assistant can change the P2 shot size and the re-water point of each zone inside its range, one small step each night. Your own value stays the centre of that range."
            : enabled
              ? "The controller continues to give every shot. The controller stops changes to the managed setpoints. They keep their current values until you change them."
              : "The controller continues to give every shot. The controller changes the managed setpoints from the probe readings, and it replaces a value that you set by hand."
        }
      />
    </>
  );
}

const STATE_CLASS: Record<AutoSetpointStatus["state"], string> = {
  tracking: "status-good",
  learning: "status-good",
  frozen: "status-paused",
  off: "status-neutral",
  unavailable: "status-neutral",
};
/** Per-zone supervisor status: state (and why it is frozen), learned peak, last change, the AI assistant. */
export function AutoZoneChip({ status, name }: { status: AutoSetpointStatus; name?: string }) {
  const hold = autoHoldText(status),
    reason = autoFrozenReason(status);
  return (
    <div className="auto-chip" data-auto-state={status.state} title={autoStatusText(status)}>
      <Badge variant="outline" className={STATE_CLASS[status.state]}>
        <span className="status-dot" />
        {name ? `${name} · ` : ""}Auto · {autoStateLabel(status.state)}
      </Badge>
      {reason && (
        <span>
          Frozen because <b>{reason}</b>
        </span>
      )}
      <span>
        Learned peak{" "}
        <b>{status.learnedPeak === null ? "not yet known" : `${status.learnedPeak.toFixed(1)}%`}</b>
        {hold ? ` (${hold})` : ""}
      </span>
      <span>
        Last change <b>{status.lastChange ?? "none yet"}</b>
      </span>
      <span>
        AI assistant: <b>{status.jev ?? "not reported"}</b>
      </span>
    </div>
  );
}
export function AutoBadge() {
  return (
    <Badge
      variant="outline"
      className="auto-badge"
      title="Managed by auto setpoints. Auto setpoints can change this setting."
    >
      <Sparkles aria-hidden="true" />
      Auto
    </Badge>
  );
}
