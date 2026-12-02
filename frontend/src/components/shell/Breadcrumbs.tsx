/**
 * Breadcrumb trail for detail pages (`Clubs / Debate Society`).
 */

import { ChevronRight } from "lucide-react";
import type React from "react";
import { Fragment } from "react";
import { Link } from "react-router-dom";
import { cn } from "../../lib/utils";

/** One step in a {@link Breadcrumbs} trail. */
export interface Crumb {
  label: string;
  /** Destination; omit for the current page (the last crumb). */
  to?: string;
}

/** Props for {@link Breadcrumbs}. */
export interface BreadcrumbsProps {
  items: Crumb[];
  /**
   * Keep the last crumb at its full width, and cap each earlier crumb at half the trail so a long
   * earlier label truncates. Use it when the last crumb is short, such as "Poster" after an event
   * title. By default the last crumb is the one that truncates.
   */
  keepLastWhole?: boolean;
}

/**
 * The class for one crumb's list item. By default the earlier crumbs keep their width and the last
 * one shrinks. With `keepLastWhole`, the last one keeps its width and the earlier ones are capped.
 *
 * @param last - Whether the crumb is the current page.
 * @param keepLastWhole - Whether the trail keeps its last crumb whole.
 * @returns The class names for the list item.
 */
function crumbClassName(last: boolean, keepLastWhole: boolean): string {
  if (keepLastWhole) return last ? "shrink-0" : "max-w-1/2 shrink-0";
  return last ? "min-w-0" : "flex-shrink-0";
}

/**
 * Breadcrumb navigation landmark. Ancestors are links with a 44px touch target; the last item is
 * the current page (`aria-current="page"`) and truncates on one line, unless `keepLastWhole` says
 * otherwise.
 *
 * @param props - Trail from the section root to the current page, and whether to keep the last
 *   crumb whole.
 * @returns The breadcrumb `nav`.
 */
export const Breadcrumbs: React.FC<BreadcrumbsProps> = ({ items, keepLastWhole = false }) => (
  <nav aria-label="Breadcrumb">
    <ol className="flex min-w-0 items-center text-small text-muted">
      {items.map((item, index) => {
        const last = index === items.length - 1;
        const capped = keepLastWhole && !last;
        return (
          <Fragment key={`${item.label}-${item.to ?? "current"}`}>
            <li className={crumbClassName(last, keepLastWhole)}>
              {item.to && !last ? (
                <Link
                  to={item.to}
                  className={cn(
                    "inline-flex min-h-11 items-center text-link hover:underline",
                    capped && "max-w-full",
                  )}
                >
                  {capped ? <span className="min-w-0 truncate">{item.label}</span> : item.label}
                </Link>
              ) : (
                <span aria-current="page" className="block truncate font-semibold text-text">
                  {item.label}
                </span>
              )}
            </li>
            {!last && (
              <li aria-hidden="true" className="flex flex-shrink-0 px-1.5">
                <ChevronRight className="h-4 w-4" aria-hidden="true" />
              </li>
            )}
          </Fragment>
        );
      })}
    </ol>
  </nav>
);
