import { useEffect, useRef } from "react";
import { Tabs, TabsList, TabsTab } from "@ui-sdk/react/tabs";
import { NAV_TREE } from "@/lib/nav-tree";
import { sectionOf, type Page, type Section } from "@/lib/routes";
import "./page-tabs.css";

export const SECTION_LABELS = Object.fromEntries(
  NAV_TREE.map((group) => [group.section, group.label]),
) as Record<Section, string>;

export const TABS = Object.fromEntries(
  NAV_TREE.map((group) => [group.section, group.items]),
) as Record<Section, { page: Page; label: string; short?: string }[]>;

const OFF_MENU_LABELS: Partial<Record<Page, string>> = {
  zone: "Zone",
  "history/drivers": "Dryback drivers",
};

export function pageLabel(page: Page): string {
  return (
    OFF_MENU_LABELS[page] ??
    TABS[sectionOf(page)].find((tab) => tab.page === page)?.label ??
    SECTION_LABELS.overview
  );
}

export function PageTabs({
  page,
  navigate,
  badges = {},
  roomName,
  zoneName,
}: {
  page: Page;
  navigate: (page: Page) => void;
  badges?: Partial<Record<Page, number>>;
  roomName?: string;
  zoneName?: string;
}) {
  const section = sectionOf(page);
  const baseTabs = TABS[section];
  const row = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const nav = row.current;
    const active = nav?.querySelector<HTMLElement>('[data-selected], [aria-current="page"]');
    if (!nav || !active || nav.scrollWidth <= nav.clientWidth) return;
    nav.scrollLeft = active.offsetLeft - (nav.clientWidth - active.offsetWidth) / 2;
  }, [page]);

  const tabs =
    section === "overview"
      ? [
          { page: "all-zones" as Page, label: "All rooms", short: "All rooms" },
          {
            page: "today" as Page,
            label: roomName ? `${roomName}` : "Room view",
            short: roomName || "Room",
          },
          ...(page === "zone" && zoneName
            ? [{ page: "zone" as Page, label: zoneName, short: zoneName }]
            : []),
        ]
      : baseTabs;

  if (tabs.length < 2) return null;

  return (
    <Tabs
      value={page}
      onValueChange={(next) => {
        if (next && next !== page) navigate(next as Page);
      }}
    >
      <TabsList
        ref={row}
        className="page-tabs"
        data-section={section}
        aria-label={`${SECTION_LABELS[section]} pages`}
      >
        {tabs.map((tab) => (
          <TabsTab
            key={tab.page}
            value={tab.page}
            aria-current={tab.page === page ? "page" : undefined}
          >
            <span className="page-tab-full">{tab.label}</span>
            <span className="page-tab-short">{tab.short ?? tab.label}</span>
            {badges[tab.page] ? (
              <em className="page-tab-count" aria-label={`${badges[tab.page]} unsaved`}>
                {badges[tab.page]}
              </em>
            ) : null}
          </TabsTab>
        ))}
      </TabsList>
    </Tabs>
  );
}
