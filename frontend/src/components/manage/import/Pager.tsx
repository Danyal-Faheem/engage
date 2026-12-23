/**
 * Previous and next buttons under a list that the server sends in pages.
 */

import type React from "react";
import { Button } from "../../common/Button";

/** Props for {@link Pager}. */
interface PagerProps {
  /** What the list holds, for the name of the landmark and the text, such as "Rows". */
  noun: string;
  page: number;
  pageSize: number;
  /** How many items there are on all pages. */
  count: number;
  onChange: (page: number) => void;
}

/**
 * Says which part of a list shows and moves through the rest.
 *
 * @param props - The position in the list and what to do on a change.
 * @returns The controls, or nothing when everything fits on one page.
 */
export const Pager: React.FC<PagerProps> = ({ noun, page, pageSize, count, onChange }) => {
  if (count <= pageSize) return null;
  const number = (n: number) => n.toLocaleString("en-US");
  const last = Math.min(page * pageSize, count);
  return (
    <nav
      aria-label={`Pages of ${noun.toLowerCase()}`}
      className="flex flex-wrap items-center justify-between gap-3"
    >
      <p role="status" className="text-small text-muted">
        {noun} {number((page - 1) * pageSize + 1)} to {number(last)} of {number(count)}
      </p>
      <div className="flex gap-2">
        <Button variant="outline" disabled={page === 1} onClick={() => onChange(page - 1)}>
          Previous
        </Button>
        <Button variant="outline" disabled={last === count} onClick={() => onChange(page + 1)}>
          Next
        </Button>
      </div>
    </nav>
  );
};
