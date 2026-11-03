import type React from "react";
import { useRef } from "react";
import { NavLink } from "react-router-dom";
import { nextTabIndex } from "../../lib/tabs";
import { cn } from "../../lib/utils";

const LIST =
  "flex gap-1 overflow-x-auto border-b border-border [scrollbar-width:none] [&::-webkit-scrollbar]:hidden";

const TAB_BASE =
  "relative -mb-px inline-flex shrink-0 items-center gap-2 border-b-2 px-3 min-h-11 pointer-coarse:min-h-12 text-body font-semibold whitespace-nowrap transition-colors cursor-pointer select-none";
const TAB_ACTIVE = "border-primary text-text";
const TAB_IDLE = "border-transparent text-muted hover:text-text hover:border-border";

/** One tab in a {@link Tabs} list. */
export interface TabItem {
  /** Stable id; becomes part of the tab and panel DOM ids. */
  id: string;
  /** Visible label. Tabs are always labelled; no icon-only mode. */
  label: React.ReactNode;
  /** Optional decorative icon shown before the label. */
  icon?: React.ReactNode;
}

/** Props for {@link Tabs}. */
export interface TabsProps {
  /** Accessible name of the tab list. */
  label: string;
  tabs: TabItem[];
  /** Id of the selected tab. */
  value: string;
  onChange: (id: string) => void;
  /** Prefix for DOM ids; pair with {@link tabPanelProps} to link each panel. */
  idPrefix: string;
  className?: string;
}

/**
 * Props for the panel that belongs to a tab, so `aria-controls`/`aria-labelledby` line up.
 *
 * @param idPrefix - The `idPrefix` given to {@link Tabs}.
 * @param id - Id of the tab the panel belongs to.
 * @returns Attributes to spread on the panel element.
 */
export function tabPanelProps(
  idPrefix: string,
  id: string,
): { role: "tabpanel"; id: string; "aria-labelledby": string; tabIndex: 0 } {
  return {
    role: "tabpanel",
    id: `${idPrefix}-panel-${id}`,
    "aria-labelledby": `${idPrefix}-tab-${id}`,
    tabIndex: 0,
  };
}

/**
 * Underline tabs that switch content on the same page (`role="tablist"`).
 *
 * Roving tabindex: only the selected tab is in the tab order; Arrow keys, Home and End move and
 * select (automatic activation). The active tab has a 2px primary underline.
 *
 * @param props - Tabs, selected id, change handler and id prefix.
 * @returns The tab list; render each panel with {@link tabPanelProps}.
 */
export const Tabs: React.FC<TabsProps> = ({
  label,
  tabs,
  value,
  onChange,
  idPrefix,
  className,
}) => {
  const refs = useRef<Array<HTMLButtonElement | null>>([]);

  const onKeyDown = (event: React.KeyboardEvent<HTMLButtonElement>, index: number): void => {
    const next = nextTabIndex(event.key, index, tabs.length);
    if (next === null) return;
    event.preventDefault();
    const target = tabs[next];
    if (!target) return;
    refs.current[next]?.focus();
    onChange(target.id);
  };

  return (
    <div role="tablist" aria-label={label} className={cn(LIST, className)}>
      {tabs.map((tab, index) => {
        const selected = tab.id === value;
        return (
          <button
            key={tab.id}
            ref={(node) => {
              refs.current[index] = node;
            }}
            type="button"
            role="tab"
            id={`${idPrefix}-tab-${tab.id}`}
            aria-selected={selected}
            aria-controls={`${idPrefix}-panel-${tab.id}`}
            tabIndex={selected ? 0 : -1}
            onClick={() => onChange(tab.id)}
            onKeyDown={(event) => onKeyDown(event, index)}
            className={cn(TAB_BASE, selected ? TAB_ACTIVE : TAB_IDLE)}
          >
            {tab.icon}
            {tab.label}
          </button>
        );
      })}
    </div>
  );
};

/** One destination in {@link NavTabs}. */
export interface NavTabItem {
  to: string;
  label: React.ReactNode;
  /** Optional decorative icon shown before the label. */
  icon?: React.ReactNode;
  /** Match the path exactly (use for the root destination). */
  end?: boolean;
}

/** Props for {@link NavTabs}. */
export interface NavTabsProps {
  /** Accessible name of the navigation landmark. */
  label: string;
  items: NavTabItem[];
  className?: string;
}

/**
 * Underline tabs that are real links (a `nav` landmark): the current page gets
 * `aria-current="page"` and a 2px primary underline. Plain Tab-key order; no tablist role.
 *
 * @param props - Landmark name and destinations.
 * @returns The navigation tabs.
 */
export const NavTabs: React.FC<NavTabsProps> = ({ label, items, className }) => (
  <nav aria-label={label} className={cn(LIST, className)}>
    {items.map((item) => (
      <NavLink
        key={item.to}
        to={item.to}
        end={item.end}
        className={({ isActive }) => cn(TAB_BASE, isActive ? TAB_ACTIVE : TAB_IDLE)}
      >
        {item.icon}
        {item.label}
      </NavLink>
    ))}
  </nav>
);
