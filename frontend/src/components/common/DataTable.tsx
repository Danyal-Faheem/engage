import { ArrowDown, ArrowUp, ChevronsUpDown } from "lucide-react";
import React, { useMemo, useState } from "react";
import { useMediaQuery } from "../../hooks/useMediaQuery";
import { cn } from "../../lib/utils";

/** Viewport width under which rows stack into label/value blocks (matches the Modal sheet). */
const STACK_QUERY = "(max-width: 639px)";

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
  /**
   * Makes this column the row's name: a `th scope="row"` in the table and the title of the
   * stacked block. Use it on the first column.
   */
  rowHeader?: boolean;
  /**
   * Marks a column of buttons. The header text stays for screen readers only, and the stacked
   * layout shows the cell full width without a label.
   */
  isAction?: boolean;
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
 * sortable headers are real buttons with `aria-sort`, and numbers are tabular. Under 640px the
 * table becomes a list of stacked blocks, ListRow style: the row-header column as the title, then
 * one label/value line per column, so nothing scrolls sideways. Sorting stays available there as
 * a row of "Sort by" buttons.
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

  const isStacked = useMediaQuery(STACK_QUERY);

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
      {isStacked ? (
        <StackedRows
          caption={caption}
          hideCaption={hideCaption}
          columns={columns}
          rows={sorted}
          rowKey={rowKey}
          empty={empty}
          sort={sort}
          onSort={toggleSort}
        />
      ) : (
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
                      <span className={cn(column.isAction && "sr-only")}>{column.header}</span>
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
                  {columns.map((column) => {
                    const Cell = column.rowHeader ? "th" : "td";
                    return (
                      <Cell
                        key={column.key}
                        scope={column.rowHeader ? "row" : undefined}
                        className={cn(
                          "h-(--row-height) px-3 text-text",
                          column.rowHeader && "font-medium",
                          column.align === "right" && "text-right",
                        )}
                      >
                        {column.cell(row)}
                      </Cell>
                    );
                  })}
                </tr>
              ))
            )}
          </tbody>
        </table>
      )}
    </section>
  );
}

interface StackedRowsProps<Row> {
  caption: string;
  hideCaption: boolean;
  columns: DataTableColumn<Row>[];
  rows: Row[];
  rowKey: (row: Row) => string;
  empty?: React.ReactNode;
  sort: SortState;
  onSort: (key: string) => void;
}

/** The under-640px layout of {@link DataTable}: a list of stacked label/value blocks. */
function StackedRows<Row>({
  caption,
  hideCaption,
  columns,
  rows,
  rowKey,
  empty,
  sort,
  onSort,
}: StackedRowsProps<Row>): React.ReactElement {
  const titleColumn = columns.find((c) => c.rowHeader);
  const dataColumns = columns.filter((c) => c !== titleColumn && !c.isAction);
  const actionColumns = columns.filter((c) => c.isAction);
  const sortable = columns.filter((c) => c.sortValue);

  return (
    <div>
      <p className={cn("px-3 py-2 font-semibold text-text", hideCaption && "sr-only")}>{caption}</p>
      {sortable.length > 0 && (
        <div className="flex flex-wrap items-center gap-2 border-y border-border bg-surface-subtle px-3 py-2">
          <span className="text-small text-muted">Sort by</span>
          {sortable.map((column) => {
            const active = sort?.key === column.key ? sort : null;
            return (
              <button
                key={column.key}
                type="button"
                aria-pressed={Boolean(active)}
                onClick={() => onSort(column.key)}
                className={cn(
                  "inline-flex min-h-8 pointer-coarse:min-h-(--control-height-touch) cursor-pointer items-center gap-1 rounded-control border px-3 text-small font-medium",
                  active
                    ? "border-primary bg-surface text-text"
                    : "border-control bg-surface text-muted",
                )}
              >
                {column.header}
                {active?.direction === "ascending" && (
                  <>
                    <ArrowUp className="size-4" aria-hidden="true" />
                    <span className="sr-only">ascending</span>
                  </>
                )}
                {active?.direction === "descending" && (
                  <>
                    <ArrowDown className="size-4" aria-hidden="true" />
                    <span className="sr-only">descending</span>
                  </>
                )}
              </button>
            );
          })}
        </div>
      )}
      {rows.length === 0 && empty ? (
        <p className="px-3 py-4 text-muted">{empty}</p>
      ) : (
        <ul>
          {rows.map((row) => (
            <li
              key={rowKey(row)}
              className="space-y-2 border-b border-border px-3 py-3 last:border-b-0"
            >
              {titleColumn && (
                <div className="text-subheading text-text">{titleColumn.cell(row)}</div>
              )}
              {dataColumns.length > 0 && (
                <dl className="space-y-1">
                  {dataColumns.map((column) => (
                    <div key={column.key} className="flex items-center justify-between gap-3">
                      <dt className="text-small text-muted">{column.header}</dt>
                      <dd className="min-w-0 text-right text-small tabular-nums text-text">
                        {column.cell(row)}
                      </dd>
                    </div>
                  ))}
                </dl>
              )}
              {actionColumns.length > 0 && (
                <div className="flex flex-wrap items-center gap-2">
                  {actionColumns.map((column) => (
                    <React.Fragment key={column.key}>{column.cell(row)}</React.Fragment>
                  ))}
                </div>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
