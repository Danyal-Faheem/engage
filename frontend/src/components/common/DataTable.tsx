import { ArrowDown, ArrowUp, ChevronsUpDown } from "lucide-react";
import type React from "react";
import { useMemo, useState } from "react";
import { cn } from "../../lib/utils";

/** Column definition for {@link DataTable}. */
export interface DataTableColumn<Row> {
  /** Stable key for the column. */
  key: string;
  /** Header text. */
  header: string;
  /** Renders the cell for a row. */
  cell: (row: Row) => React.ReactNode;
  /** Value to sort by; the column is sortable only when this is set. */
  sortValue?: (row: Row) => string | number;
  /** Right-align numeric columns; digits are always tabular. */
  align?: "left" | "right";
}

/** Props for {@link DataTable}. */
export interface DataTableProps<Row> {
  /** Names the table for assistive tech and is shown above it unless `hideCaption` is set. */
  caption: string;
  /** Visually hide the caption (it stays available to screen readers). */
  hideCaption?: boolean;
  columns: DataTableColumn<Row>[];
  rows: Row[];
  rowKey: (row: Row) => string;
  /** Shown in place of the body when there are no rows. */
  empty?: React.ReactNode;
  className?: string;
}

type SortState = { key: string; direction: "ascending" | "descending" } | null;

/**
 * Compact table for officer and dense data (roster, attendance). Students get `ListRow`s.
 *
 * Rows use the compact density (`--row-height` 44px), the header is sticky on the subtle surface,
 * sortable headers are real buttons with `aria-sort`, and the scroll area is a labelled, keyboard
 * focusable region so narrow screens scroll the table instead of the page.
 *
 * @param props - Caption, columns, rows and a row key.
 * @returns The table inside a scroll region.
 */
export function DataTable<Row>({
  caption,
  hideCaption = false,
  columns,
  rows,
  rowKey,
  empty,
  className,
}: DataTableProps<Row>): React.ReactElement {
  const [sort, setSort] = useState<SortState>(null);

  const sorted = useMemo(() => {
    const column = columns.find((c) => c.key === sort?.key);
    if (!sort || !column?.sortValue) return rows;
    const value = column.sortValue;
    const factor = sort.direction === "ascending" ? 1 : -1;
    return [...rows].sort((a, b) => {
      const left = value(a);
      const right = value(b);
      if (typeof left === "number" && typeof right === "number") return (left - right) * factor;
      return String(left).localeCompare(String(right), undefined, { numeric: true }) * factor;
    });
  }, [columns, rows, sort]);

  const toggleSort = (key: string): void => {
    setSort((current) => {
      if (current?.key !== key) return { key, direction: "ascending" };
      if (current.direction === "ascending") return { key, direction: "descending" };
      return null;
    });
  };

  return (
    <section
      aria-label={caption}
      // biome-ignore lint/a11y/noNoninteractiveTabindex: a scrollable region must be keyboard reachable
      tabIndex={0}
      data-density="compact"
      className={cn(
        "max-h-[70vh] overflow-auto rounded-card border border-border bg-surface",
        className,
      )}
    >
      <table className="w-full border-collapse text-left text-small tabular-nums">
        <caption
          className={cn("px-3 py-2 text-left font-semibold text-text", hideCaption && "sr-only")}
        >
          {caption}
        </caption>
        <thead className="sticky top-0 z-10 bg-surface-subtle">
          <tr>
            {columns.map((column) => {
              const active = sort?.key === column.key ? sort : null;
              return (
                <th
                  key={column.key}
                  scope="col"
                  aria-sort={column.sortValue ? (active?.direction ?? "none") : undefined}
                  className={cn(
                    "h-(--row-height) border-b border-border px-3 font-semibold text-text",
                    column.align === "right" && "text-right",
                  )}
                >
                  {column.sortValue ? (
                    <button
                      type="button"
                      onClick={() => toggleSort(column.key)}
                      className={cn(
                        "inline-flex items-center gap-1 rounded-control font-semibold cursor-pointer hover:text-link",
                        column.align === "right" && "flex-row-reverse",
                      )}
                    >
                      {column.header}
                      {active?.direction === "ascending" ? (
                        <ArrowUp className="size-4" aria-hidden="true" />
                      ) : active?.direction === "descending" ? (
                        <ArrowDown className="size-4" aria-hidden="true" />
                      ) : (
                        <ChevronsUpDown className="size-4 text-muted" aria-hidden="true" />
                      )}
                    </button>
                  ) : (
                    column.header
                  )}
                </th>
              );
            })}
          </tr>
        </thead>
        <tbody>
          {sorted.length === 0 && empty ? (
            <tr>
              <td colSpan={columns.length} className="px-3 py-4 text-muted">
                {empty}
              </td>
            </tr>
          ) : (
            sorted.map((row) => (
              <tr key={rowKey(row)} className="border-b border-border last:border-b-0">
                {columns.map((column) => (
                  <td
                    key={column.key}
                    className={cn(
                      "h-(--row-height) px-3 text-text",
                      column.align === "right" && "text-right",
                    )}
                  >
                    {column.cell(row)}
                  </td>
                ))}
              </tr>
            ))
          )}
        </tbody>
      </table>
    </section>
  );
}
