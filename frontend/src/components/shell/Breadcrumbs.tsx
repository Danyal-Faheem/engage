/**
 * Breadcrumb trail for detail pages (`Clubs / Debate Society`).
 */

import { ChevronRight } from "lucide-react";
import type React from "react";
import { Fragment } from "react";
import { Link } from "react-router-dom";

/** One step in a {@link Breadcrumbs} trail. */
export interface Crumb {
  label: string;
  /** Destination; omit for the current page (the last crumb). */
  to?: string;
}

/** Props for {@link Breadcrumbs}. */
export interface BreadcrumbsProps {
  items: Crumb[];
}

/**
 * Breadcrumb navigation landmark. Ancestors are links with a 44px touch target; the last item is
 * the current page (`aria-current="page"`) and truncates on one line.
 *
 * @param props - Trail from the section root to the current page.
 * @returns The breadcrumb `nav`.
 */
export const Breadcrumbs: React.FC<BreadcrumbsProps> = ({ items }) => (
  <nav aria-label="Breadcrumb">
    <ol className="flex min-w-0 items-center text-small text-muted">
      {items.map((item, index) => {
        const last = index === items.length - 1;
        return (
          <Fragment key={`${item.label}-${item.to ?? "current"}`}>
            <li className={last ? "min-w-0" : "flex-shrink-0"}>
              {item.to && !last ? (
                <Link
                  to={item.to}
                  className="inline-flex min-h-11 items-center text-link hover:underline"
                >
                  {item.label}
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
