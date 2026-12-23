/**
 * Officer seats from imported files that wait for campus staff. A file never makes anyone an
 * officer: staff choose the seats here and approve or decline them.
 */

import type React from "react";
import { useEffect, useId, useRef, useState } from "react";
import {
  SEATS_PER_DECISION,
  useDecideImportedSeats,
  useImportedSeats,
} from "../../../hooks/useImports";
import { failureAdvice } from "../../../lib/api";
import { formatDay } from "../../../lib/reportRanges";
import { pluralize } from "../../../lib/utils";
import type { ImportedSeat } from "../../../types";
import { Alert } from "../../common/Alert";
import { Button } from "../../common/Button";
import { EmptyState } from "../../common/EmptyState";
import { FormFooter } from "../../common/FormParts";
import { Skeleton } from "../../common/Skeleton";

/** What came of a decision. */
interface Decision {
  approve: boolean;
  /** How many seats were sent. */
  sent: number;
  /** The seats as they are now. One that was deleted meanwhile is missing. */
  seats: ImportedSeat[];
}

/** Props for {@link OfficerApprovalList}. */
export interface OfficerApprovalListProps {
  /** 1 on its own page, 2 as a section of an import. The section hides when nothing waits. */
  headingLevel: 1 | 2;
}

/**
 * The seats of all imports that wait for approval, with a checkbox for each.
 *
 * @param props - Where the list is shown.
 * @returns The list, the result of the last decision, and nothing in a section without seats.
 */
export const OfficerApprovalList: React.FC<OfficerApprovalListProps> = ({ headingLevel }) => {
  const id = useId();
  const waiting = useImportedSeats();
  const decide = useDecideImportedSeats();
  const [chosen, setChosen] = useState<ReadonlySet<number>>(new Set());
  const [decision, setDecision] = useState<Decision | null>(null);
  const resultRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    // The buttons that had the focus can be gone, and the result says what to do next.
    if (decision) resultRef.current?.focus();
  }, [decision]);

  const seats = waiting.data?.seats ?? [];
  const count = waiting.data?.count ?? 0;
  // A colleague can decide a seat that is chosen here, so only those that still wait count.
  const chosenIds = seats.flatMap((seat) => (chosen.has(seat.id) ? [seat.id] : []));
  const isEmpty = waiting.data !== undefined && count === 0;
  const hasNews = decision !== null || decide.isError;
  if (headingLevel === 2 && !hasNews && (waiting.isPending || isEmpty)) return null;

  const send = (approve: boolean) => {
    setDecision(null);
    decide.mutate(
      { seat_ids: chosenIds, approve },
      {
        onSuccess: (decided) => {
          setDecision({ approve, sent: chosenIds.length, seats: decided });
          // One that failed on the server still waits, and stays chosen for another try.
          setChosen(
            new Set(decided.flatMap((seat) => (seat.outcome === "pending" ? [seat.id] : []))),
          );
        },
      },
    );
  };

  const Heading = `h${headingLevel}` as const;
  return (
    <section aria-labelledby={`${id}-title`} className="space-y-4">
      <div className="max-w-prose space-y-1">
        <Heading
          id={`${id}-title`}
          className={headingLevel === 1 ? "text-title text-text" : "text-heading text-text"}
        >
          Officer seats that wait for approval
        </Heading>
        <p className="text-body text-muted">
          An officer can manage the club, also before the first sign-in. Declined people stay
          members. You can change officers later on the club page.
          {headingLevel === 2 && " This list has the seats of all imports."}
        </p>
      </div>

      {decision && (
        <div ref={resultRef} tabIndex={-1} className="rounded-card">
          <DecisionResult decision={decision} />
        </div>
      )}
      {decide.isError && (
        <Alert variant="danger" title="The decision may be incomplete">
          <p>{failureAdvice(decide.error)}</p>
          <p>Some seats may be decided already. Check the list.</p>
        </Alert>
      )}
      {waiting.isPending && (
        <div role="status" aria-busy="true">
          <span className="sr-only">Loading officer seats</span>
          <Skeleton className="h-48 w-full" />
        </div>
      )}
      {waiting.isError && (
        <Alert
          variant="danger"
          title="The officer seats could not load"
          action={
            <Button variant="outline" size="sm" onClick={() => waiting.refetch()}>
              Try again
            </Button>
          }
        >
          {failureAdvice(waiting.error)}
        </Alert>
      )}
      {isEmpty && (
        <EmptyState
          title="No officer seats wait"
          description="They come from files of memberships in which someone has the role officer."
        />
      )}

      {seats.length > 0 && (
        <>
          <fieldset className="min-w-0">
            <legend className="sr-only">Officer seats</legend>
            {seats.length > 1 && (
              <label className="flex min-h-11 cursor-pointer items-center gap-3 border-b border-border px-1 text-body font-semibold text-text">
                <input
                  type="checkbox"
                  checked={chosenIds.length === seats.length}
                  ref={(box) => {
                    if (box) {
                      box.indeterminate = chosenIds.length > 0 && chosenIds.length < seats.length;
                    }
                  }}
                  onChange={(event) =>
                    setChosen(new Set(event.target.checked ? seats.map((seat) => seat.id) : []))
                  }
                  className="size-5 shrink-0 accent-primary"
                />
                Choose all {seats.length}
              </label>
            )}
            {seats.map((seat) => (
              <SeatRow
                key={seat.id}
                seat={seat}
                isChosen={chosen.has(seat.id)}
                onChange={(isChosen) =>
                  setChosen((before) => {
                    const next = new Set(before);
                    if (isChosen) next.add(seat.id);
                    else next.delete(seat.id);
                    return next;
                  })
                }
              />
            ))}
          </fieldset>
          {count > seats.length && (
            <p className="text-small text-muted">
              These are the first {SEATS_PER_DECISION} of {count.toLocaleString("en-US")} seats. The
              next ones follow when you have decided these.
            </p>
          )}
          <FormFooter note={chosenIds.length === 0 && "Choose at least one seat first."}>
            <Button
              variant="outline"
              disabled={chosenIds.length === 0 || decide.isPending}
              isLoading={decide.isPending && !decide.variables.approve}
              onClick={() => send(false)}
            >
              Decline
            </Button>
            <Button
              disabled={chosenIds.length === 0 || decide.isPending}
              isLoading={decide.isPending && decide.variables.approve}
              onClick={() => send(true)}
            >
              {chosenIds.length === 0
                ? "Approve officers"
                : `Approve ${chosenIds.length} ${pluralize(chosenIds.length, "officer")}`}
            </Button>
          </FormFooter>
        </>
      )}
    </section>
  );
};

/** Props for {@link SeatRow}. */
interface SeatRowProps {
  seat: ImportedSeat;
  isChosen: boolean;
  onChange: (isChosen: boolean) => void;
}

/**
 * One seat: who, in which role at which club, from which system, and until when.
 *
 * @param props - The seat and whether it is chosen.
 * @returns A checkbox with its label.
 */
const SeatRow: React.FC<SeatRowProps> = ({ seat, isChosen, onChange }) => (
  <label className="flex min-h-(--row-height) cursor-pointer items-start gap-3 border-b border-border px-1 py-3 hover:bg-surface-subtle has-checked:bg-surface-tint">
    <input
      type="checkbox"
      checked={isChosen}
      onChange={(event) => onChange(event.target.checked)}
      className="mt-0.5 size-5 shrink-0 accent-primary"
    />
    <span className="min-w-0 flex-1 break-words">
      <span className="block text-body font-semibold text-text">{seat.member_name}</span>
      <span className="block text-body text-text">
        {seat.officer_title || "Officer"}, {seat.organization.name}
      </span>
      <span className="block text-small text-muted">
        {[
          `From ${seat.source_label}`,
          seat.term_name,
          seat.ends_on ? `Ends ${formatDay(seat.ends_on)}` : "No end date",
          !seat.has_signed_in && "Not signed in yet",
        ]
          .filter(Boolean)
          .join(" · ")}
      </span>
    </span>
  </label>
);

/**
 * Says what came of a decision, and lists the seats that turned out differently with the reason.
 *
 * @param props - The decision and the seats as they are now.
 * @returns An alert.
 */
const DecisionResult: React.FC<{ decision: Decision }> = ({ decision }) => {
  const { approve, sent, seats } = decision;
  const wanted = approve ? "appointed" : "declined";
  const done = seats.filter((seat) => seat.outcome === wanted).length;
  const unsaved = seats.filter((seat) => seat.outcome === "pending").length;
  const others = seats.filter((seat) => seat.outcome !== wanted && seat.outcome !== "pending");
  const gone = sent - seats.length;
  const title =
    done === 0
      ? `No officer seat was ${approve ? "approved" : "declined"}`
      : `${done} officer ${pluralize(done, "seat")} ${approve ? "approved" : "declined"}`;
  return (
    <Alert role="status" variant={done < sent ? "warning" : "success"} title={title}>
      {others.length > 0 && (
        <>
          <p>
            {others.length} {pluralize(others.length, "seat was", "seats were")} not{" "}
            {approve ? "approved" : "declined"}:
          </p>
          <ul className="list-disc space-y-0.5 pl-5">
            {others.map((seat) => (
              <li key={seat.id}>
                {seat.member_name}, {seat.organization.name}: {seatReason(seat)}
              </li>
            ))}
          </ul>
        </>
      )}
      {unsaved > 0 && (
        <p>
          {unsaved}{" "}
          {pluralize(
            unsaved,
            "seat was not saved and still waits",
            "seats were not saved and still wait",
          )}
          . Try again.
        </p>
      )}
      {gone > 0 && (
        <p>
          {gone} {pluralize(gone, "seat no longer exists", "seats no longer exist")}.
        </p>
      )}
    </Alert>
  );
};

/**
 * Why a seat is not what staff just asked for.
 *
 * @param seat - The seat as it is now.
 * @returns The reason from the server, or that a colleague was faster.
 */
function seatReason(seat: ImportedSeat): string {
  if (seat.skip_reason) return seat.skip_reason;
  return seat.outcome === "appointed"
    ? "A colleague approved it before."
    : "A colleague declined it before.";
}
