/**
 * Editable rows for a club's links, up to three, used by the Edit club dialog. Each row has a
 * link name and a link; a row can be removed, and "Add link" disappears at the limit.
 */

import type React from "react";
import { useEffect, useRef } from "react";
import { CLUB_LINK_LABEL_MAX_LENGTH, type ClubLinkRow, MAX_CLUB_LINKS } from "../../lib/clubLinks";
import { Button } from "../common/Button";
import { FormField } from "../common/FormField";
import { Input } from "../common/Input";

/** Props for {@link ClubLinksField}. */
export interface ClubLinksFieldProps {
  /** Id prefix for the rows' controls, so each control has a unique id. */
  id: string;
  /** The rows as the officer left them. */
  rows: ClubLinkRow[];
  /** Called with the new rows after any change. */
  onChange: (rows: ClubLinkRow[]) => void;
  /** Message for the first problem with the links, shown under the rows. */
  error?: string;
}

/**
 * The links group: a legend, a hint, one name and link pair per row with a Remove action, and an
 * "Add link" action. Focus moves to the new row after "Add link", and to the next row or the
 * add action after a removal, so keyboard users are not left on a control that has gone.
 *
 * @param props - The rows, how to change them, and any message to show.
 * @returns A fieldset that edits the club's links.
 */
export const ClubLinksField: React.FC<ClubLinksFieldProps> = ({ id, rows, onChange, error }) => {
  const pendingFocus = useRef<string | null>(null);

  // Runs after every render, so the control to focus exists by the time it is focused.
  useEffect(() => {
    const target = pendingFocus.current;
    if (!target) return;
    pendingFocus.current = null;
    document.getElementById(target)?.focus();
  });

  const labelId = (index: number) => `${id}-${index}-label`;
  const updateRow = (index: number, patch: Partial<ClubLinkRow>) => {
    onChange(rows.map((row, position) => (position === index ? { ...row, ...patch } : row)));
  };
  const addRow = () => {
    pendingFocus.current = labelId(rows.length);
    onChange([...rows, { label: "", url: "" }]);
  };
  const removeRow = (index: number) => {
    // Focus the row above the removed one, or the first row, or "Add link" when no rows remain.
    const remaining = rows.length - 1;
    pendingFocus.current =
      remaining > 0 ? labelId(Math.max(0, Math.min(index - 1, remaining - 1))) : `${id}-add`;
    onChange(rows.filter((_, position) => position !== index));
  };

  const hintId = `${id}-hint`;
  const errorId = error ? `${id}-error` : undefined;

  return (
    <fieldset
      className="min-w-0 space-y-3"
      aria-describedby={[hintId, errorId].filter(Boolean).join(" ")}
    >
      <legend className="text-body font-semibold text-text">Links (optional)</legend>
      <p id={hintId} className="text-small text-muted">
        For example, your Instagram or a sign-up form.
      </p>

      {rows.map((row, index) => (
        <div
          // biome-ignore lint/suspicious/noArrayIndexKey: rows have no id and change only by removal.
          key={index}
          className="grid grid-cols-1 gap-3 sm:grid-cols-[minmax(0,1fr)_minmax(0,2fr)_auto] sm:items-end"
        >
          <FormField id={labelId(index)} label="Name">
            {(a11y) => (
              <Input
                {...a11y}
                aria-label={`Link ${index + 1} name`}
                value={row.label}
                maxLength={CLUB_LINK_LABEL_MAX_LENGTH}
                onChange={(e) => updateRow(index, { label: e.target.value })}
              />
            )}
          </FormField>
          <FormField id={`${id}-${index}-url`} label="Address">
            {(a11y) => (
              <Input
                {...a11y}
                aria-label={`Link ${index + 1} address`}
                type="url"
                value={row.url}
                maxLength={500}
                placeholder="https://..."
                onChange={(e) => updateRow(index, { url: e.target.value })}
              />
            )}
          </FormField>
          <Button
            type="button"
            variant="tertiary"
            className="min-h-11 justify-self-start"
            onClick={() => removeRow(index)}
          >
            Remove
            <span className="sr-only"> link {index + 1}</span>
          </Button>
        </div>
      ))}

      {rows.length < MAX_CLUB_LINKS && (
        <Button
          type="button"
          id={`${id}-add`}
          variant="outline"
          className="min-h-11"
          onClick={addRow}
        >
          Add link
        </Button>
      )}

      {error && (
        <p id={errorId} className="text-small text-danger-text">
          {error}
        </p>
      )}
    </fieldset>
  );
};
