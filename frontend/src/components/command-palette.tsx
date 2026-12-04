import { useMemo, useState } from "react";
import {
  Command,
  CommandEmpty,
  CommandInput,
  CommandItem,
  CommandList,
} from "@ui-sdk/react/command";
import {
  Dialog,
  DialogBackdrop,
  DialogContent,
  DialogTitle,
  DialogTrigger,
} from "@ui-sdk/react/dialog";
import { useShortcut, useShortcutHint } from "@ui-sdk/react/shortcuts";
import { paletteEntries, searchPalette, type PaletteEntry } from "@/lib/command-palette";
import type { Controller } from "@/lib/types";

const SHOWN = 12;

export function CommandPalette({
  controller,
  jump,
}: {
  controller: Controller;
  jump: (entry: PaletteEntry) => void;
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const hint = useShortcutHint("mod+k");
  const found = useMemo(
    () => (open ? searchPalette(paletteEntries(controller), query).slice(0, SHOWN) : []),
    [open, controller, query],
  );
  const entryKey = (entry: PaletteEntry) => `${entry.room ?? ""}|${entry.hash}|${entry.label}`;
  const byKey = useMemo(() => new Map(found.map((e) => [entryKey(e), e])), [found]);

  const openPalette = () => {
    setQuery("");
    setOpen(true);
  };

  useShortcut("mod+k", openPalette, { description: "Jump to a page, room, zone or action" });
  useShortcut("/", openPalette, { description: "Jump to a page, room, zone or action" });

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (next) setQuery("");
        setOpen(next);
      }}
    >
      <DialogTrigger className="jump-to" aria-keyshortcuts={hint.ariaKeyshortcuts}>
        Jump to…<kbd aria-hidden="true">{hint.text}</kbd>
      </DialogTrigger>
      <DialogBackdrop className="command-palette-backdrop" />
      <DialogContent className="command-palette" aria-label="Jump to">
        <DialogTitle className="sr-only">Jump to</DialogTitle>
        <Command
          query={query}
          onQueryChange={setQuery}
          filter={() => true}
          autoHighlight
          onAction={(value) => {
            const entry = byKey.get(value);
            if (!entry) return;
            setOpen(false);
            jump(entry);
          }}
        >
          <CommandInput
            className="command-palette-input"
            aria-label="Jump to a page, room, zone or action"
            placeholder="Jump to a page, room, zone or action"
            autoComplete="off"
            spellCheck={false}
          />
          <CommandList className="command-palette-list" aria-label="Places">
            {found.map((entry) => (
              <CommandItem
                key={entryKey(entry)}
                value={entryKey(entry)}
                label={entry.label}
                className="command-palette-item"
              >
                <span className="command-palette-label">{entry.label}</span>
                <span className="command-palette-hint">{entry.hint}</span>
              </CommandItem>
            ))}
          </CommandList>
          {open && found.length === 0 && (
            <CommandEmpty className="command-palette-empty">
              Nothing matches “{query.trim()}”.
            </CommandEmpty>
          )}
        </Command>
      </DialogContent>
    </Dialog>
  );
}
