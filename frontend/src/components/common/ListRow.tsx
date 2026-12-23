import React from "react";
import { Link } from "react-router-dom";
import { cn } from "../../lib/utils";

/** Props for {@link ListRow}. */
export interface ListRowProps {
  /** Row title (16px/600). When `to` is set it becomes the link and the whole row is its hit area. */
  title: React.ReactNode;
  /** Route the row opens. Omit for a non-navigating row. */
  to?: string;
  /** At most two short facts under the title (date, place, member count). */
  meta?: React.ReactNode[];
  /** Status label, normally a `StatusBadge`. */
  status?: React.ReactNode;
  /** Trailing action, normally one `Button`. It stays clickable above the stretched link. */
  action?: React.ReactNode;
  /** Optional leading visual such as a logo. */
  leading?: React.ReactNode;
  /** Optional full-width line under the row, for secondary tools such as an officer's PIN. */
  footer?: React.ReactNode;
  className?: string;
}

/**
 * Scannable list row for student data: title first, up to two meta items, status, then one
 * action. At least 56px tall (`--row-height`). Render inside a `ul` or `ol`. On narrow screens
 * the status and action wrap under the text instead of squeezing the title.
 *
 * The title link is stretched over the whole row (`after:absolute after:inset-0`), so the full
 * row is the target while the action sits above it. Keyboard focus shows on the link.
 *
 * @param props - Row content and optional route.
 * @returns A list item.
 */
export const ListRow: React.FC<ListRowProps> = ({
  title,
  to,
  meta,
  status,
  action,
  leading,
  footer,
  className,
}) => (
  <li
    className={cn(
      "relative flex min-h-(--row-height) flex-wrap items-center gap-x-3 gap-y-2 border-b border-border px-1 py-3 transition-colors",
      to && "hover:bg-surface-subtle pointer-coarse:active:scale-[0.98]",
      className,
    )}
  >
    {leading && <div className="shrink-0">{leading}</div>}
    <div className="min-w-0 flex-1 basis-40">
      <div className="break-words text-subheading text-text">
        {to ? (
          <Link to={to} className="after:absolute after:inset-0 hover:underline">
            {title}
          </Link>
        ) : (
          title
        )}
      </div>
      {meta && meta.length > 0 && (
        // Below sm the facts stack with no separator, so a "·" can never end or start a wrapped
        // line. From sm up they sit on one line; each fact stays whole (nowrap, truncated). A fact
        // without a space, such as a file name, breaks where it has to.
        <p className="mt-0.5 flex flex-col text-small text-muted sm:flex-row sm:items-center sm:gap-x-2">
          {meta.slice(0, 2).map((item, index) => (
            // biome-ignore lint/suspicious/noArrayIndexKey: meta items are positional and static
            <React.Fragment key={index}>
              {index > 0 && (
                <span aria-hidden="true" className="hidden sm:inline">
                  ·
                </span>
              )}
              <span className="min-w-0 break-words sm:truncate sm:whitespace-nowrap">{item}</span>
            </React.Fragment>
          ))}
        </p>
      )}
    </div>
    {/* Always mounted so a screen reader announces a status that replaces the action; `empty:hidden`
        keeps it from taking a flex slot while there is nothing to show. */}
    <div aria-live="polite" className="relative shrink-0 empty:hidden">
      {status}
    </div>
    {action && <div className="relative z-10 ml-auto shrink-0">{action}</div>}
    {footer && <div className="relative z-10 basis-full">{footer}</div>}
  </li>
);
