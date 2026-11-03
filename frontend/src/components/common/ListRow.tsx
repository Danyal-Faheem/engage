import type React from "react";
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
  className?: string;
}

/**
 * Scannable list row for student data: title first, up to two meta items, status, then one
 * action. At least 56px tall (`--row-height`). Render inside a `ul` or `ol`.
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
  className,
}) => (
  <li
    className={cn(
      "relative flex min-h-(--row-height) items-center gap-3 border-b border-border px-1 py-3 transition-colors",
      to && "hover:bg-surface-subtle pointer-coarse:active:scale-[0.98]",
      className,
    )}
  >
    {leading && <div className="shrink-0">{leading}</div>}
    <div className="min-w-0 flex-1">
      <div className="text-subheading text-text">
        {to ? (
          <Link to={to} className="after:absolute after:inset-0 hover:underline">
            {title}
          </Link>
        ) : (
          title
        )}
      </div>
      {meta && meta.length > 0 && (
        <p className="mt-0.5 flex flex-wrap items-center gap-x-2 text-small text-muted">
          {meta.slice(0, 2).map((item, index) => (
            // biome-ignore lint/suspicious/noArrayIndexKey: meta items are positional and static
            <span key={index} className="min-w-0">
              {item}
            </span>
          ))}
        </p>
      )}
    </div>
    {status && <div className="relative shrink-0">{status}</div>}
    {action && <div className="relative z-10 shrink-0">{action}</div>}
  </li>
);
