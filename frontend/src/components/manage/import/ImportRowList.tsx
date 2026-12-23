/**
 * The rows of an import with what each one does, filtered by result. A row opens to show its
 * values: what each one became, and the column of the file it comes from.
 */

import { ChevronDown } from "lucide-react";
import type React from "react";
import { useId, useState } from "react";
import { useImportRows } from "../../../hooks/useImports";
import { failureAdvice } from "../../../lib/api";
import {
  columnOf,
  fieldLabel,
  ROW_ACTIONS,
  resultLabel,
  rowMatches,
  rowTitle,
  rowValueText,
  valueLabel,
} from "../../../lib/imports";
import { cn, pluralize } from "../../../lib/utils";
import type { ImportBatch, ImportRow, ImportRowFilter } from "../../../types";
import { Alert } from "../../common/Alert";
import { Badge } from "../../common/Badge";
import { Button } from "../../common/Button";
import { controlClassName, FormField } from "../../common/FormField";
import { Skeleton } from "../../common/Skeleton";
import { Pager } from "./Pager";

/** How many rows the server puts on a page. */
const PAGE_SIZE = 50;

/** Props for {@link ImportRowList}. */
interface ImportRowListProps {
  batch: ImportBatch;
  /** Whether the import stopped halfway, so some rows were not reached. */
  isPartial?: boolean;
}

const rowCount = (n: number) => `${n.toLocaleString("en-US")} ${pluralize(n, "row")}`;

/** Rows that staff have to look at, and the button that leads to them. */
interface Notable {
  filter: ImportRowFilter;
  label: string;
}

/** The rows that staff have to look at, the most important ones first. */
function notableRows({ kind, status, counts }: ImportBatch): Notable[] {
  const { error = 0, remarks = 0, unchanged = 0, skip = 0 } = counts;
  // Before an import, the names of these people are the only sign of a wrong ID column.
  const known = kind === "people" && status !== "applied" ? unchanged : 0;
  const found: [number, ImportRowFilter, string][] = [
    [error, "error", `Show ${rowCount(error)} with an error`],
    [remarks, "remarks", `Show ${rowCount(remarks)} with a remark`],
    [known, "unchanged", `Show ${rowCount(known)} with an account`],
    [skip, "skip", `Show ${rowCount(skip)} that ${pluralize(skip, "is", "are")} skipped`],
  ];
  return found.flatMap(([amount, filter, label]) => (amount > 0 ? [{ filter, label }] : []));
}

/**
 * The list of rows. It starts with the rows that are not imported when the import stopped,
 * otherwise with the first ones that staff have to look at.
 *
 * @param props - The import.
 * @returns The filter, the rows and the page buttons.
 */
export const ImportRowList: React.FC<ImportRowListProps> = ({ batch, isPartial = false }) => {
  const id = useId();
  // While rows are left, the counts still say what was planned, so they would not match the list.
  const notable = isPartial ? [] : notableRows(batch);
  const [filter, setFilter] = useState<ImportRowFilter | null>(
    isPartial ? "waiting" : (notable[0]?.filter ?? null),
  );
  const [page, setPage] = useState(1);
  const rows = useImportRows(batch, filter, page);
  const isDone = batch.status === "applied";
  const amount = (n: number | undefined) =>
    isPartial ? "" : ` (${(n ?? 0).toLocaleString("en-US")})`;
  const remarks = batch.counts.remarks ?? 0;
  const show = (next: ImportRowFilter | null) => {
    setFilter(next);
    setPage(1);
    // The button that was pressed goes away, and the choice says which rows show now.
    document.getElementById(`${id}-filter`)?.focus();
  };
  const total = ROW_ACTIONS.reduce((sum, name) => sum + (batch.counts[name] ?? 0), 0);

  return (
    <section aria-labelledby={`${id}-title`} className="space-y-4">
      <h2 id={`${id}-title`} className="text-heading text-text">
        Rows
      </h2>
      <div className="flex flex-wrap items-end gap-2">
        <FormField id={`${id}-filter`} label="Show" className="w-full max-w-xs">
          {(a11y) => (
            <select
              {...a11y}
              value={filter ?? ""}
              onChange={(event) => show((event.target.value || null) as ImportRowFilter | null)}
              className={controlClassName}
            >
              <option value="">All rows{amount(total)}</option>
              {ROW_ACTIONS.map((name) => (
                <option key={name} value={name}>
                  {resultLabel(name, isDone)}
                  {amount(batch.counts[name])}
                </option>
              ))}
              {(isPartial || remarks > 0) && (
                <option value="remarks">With remarks{amount(remarks)}</option>
              )}
              {isPartial && <option value="waiting">Not imported</option>}
            </select>
          )}
        </FormField>
        {notable.length > 1 &&
          notable.map(
            (rows) =>
              rows.filter !== filter && (
                <Button key={rows.filter} variant="outline" onClick={() => show(rows.filter)}>
                  {rows.label}
                </Button>
              ),
          )}
      </div>

      {rows.isPending && (
        <div role="status" aria-busy="true">
          <span className="sr-only">Loading rows</span>
          <Skeleton className="h-64 w-full" />
        </div>
      )}
      {rows.isError && (
        <Alert
          variant="danger"
          title="The rows could not load"
          action={
            <Button variant="outline" size="sm" onClick={() => rows.refetch()}>
              Try again
            </Button>
          }
        >
          {failureAdvice(rows.error)}
        </Alert>
      )}
      {rows.data?.count === 0 && (
        <p role="status" className="text-body text-muted">
          {filter === "waiting" ? "No row is left to import." : "There are no such rows."}
        </p>
      )}
      {rows.data && rows.data.results.length > 0 && (
        <>
          <ul
            aria-label="Rows of the file"
            aria-busy={rows.isPlaceholderData}
            className="border-t border-border"
          >
            {rows.data.results.map((row) => (
              <RowItem
                key={row.row_number}
                row={row}
                kind={batch.kind}
                mapping={batch.mapping}
                isPartial={isPartial}
              />
            ))}
          </ul>
          <Pager
            noun="Rows"
            page={page}
            pageSize={PAGE_SIZE}
            count={rows.data.count}
            onChange={setPage}
          />
        </>
      )}
    </section>
  );
};

/** Props for {@link RowItem}. */
interface RowItemProps {
  row: ImportRow;
  kind: ImportBatch["kind"];
  /** Column name to field, to show the names of the file. */
  mapping: ImportBatch["mapping"];
  isPartial: boolean;
}

/**
 * One row: its number, what it is about, its result, the remarks, and its values when opened.
 *
 * @param props - The row and the columns of the file.
 * @returns A list item.
 */
const RowItem: React.FC<RowItemProps> = ({ row, kind, mapping, isPartial }) => {
  const isError = row.action === "error";
  const isProcessed = row.applied_at !== null;
  const values = Object.entries(row.values).filter(([, value]) => value !== null && value !== "");
  const timeZone = typeof row.values.timezone === "string" ? row.values.timezone : undefined;
  const title = rowTitle(row);

  return (
    <li className="border-b border-border">
      <details className="group">
        <summary className="flex min-h-(--row-height) cursor-pointer list-none items-center gap-x-3 py-2 hover:bg-surface-subtle [&::-webkit-details-marker]:hidden">
          <ChevronDown
            className="size-5 shrink-0 text-muted group-open:rotate-180"
            aria-hidden="true"
          />
          <span className="min-w-16 shrink-0 whitespace-nowrap text-small text-muted">
            Row {row.row_number}
          </span>
          <span className="min-w-0 flex-1 break-words text-body font-semibold text-text">
            {title || "No values"}
            {rowMatches(kind, row).map((line) => (
              <span
                key={line}
                className={cn(
                  "block text-small font-normal",
                  // Another name behind a sign-in ID is the best sign of a wrong ID column.
                  kind === "people" && "font-semibold text-warning-text",
                )}
              >
                {line}
              </span>
            ))}
          </span>
          <span className={cn("shrink-0 text-small", isError ? "text-danger-text" : "text-muted")}>
            {isPartial && !isProcessed && !isError
              ? "Not imported"
              : resultLabel(row.action, isProcessed)}
          </span>
        </summary>
        {values.length > 0 ? (
          <dl className="grid gap-x-6 gap-y-2 pb-3 pl-8 sm:grid-cols-2">
            {values.map(([field, value]) => (
              <div key={field} className="min-w-0">
                <dt className="break-words text-small text-muted">
                  {valueLabel(mapping, field)}
                  {row.changed.includes(field) && (
                    <>
                      {" "}
                      <Badge size="sm">{isProcessed ? "Changed" : "Changes"}</Badge>
                    </>
                  )}
                </dt>
                <dd className="break-words text-body text-text">{rowValueText(value, timeZone)}</dd>
              </div>
            ))}
          </dl>
        ) : (
          <p className="pb-3 pl-8 text-small text-muted">This row has no values any more.</p>
        )}
      </details>
      {row.errors.length > 0 && (
        <ul className="space-y-1 pb-3 pl-8">
          {row.errors.map((note) => (
            <li
              key={`${note.field}-${note.code}-${note.message}`}
              className="break-words text-small text-text"
            >
              {note.field && (
                <strong className="font-semibold">
                  {columnOf(mapping, note.field) ?? fieldLabel(note.field)}:{" "}
                </strong>
              )}
              {note.message}
            </li>
          ))}
        </ul>
      )}
    </li>
  );
};
