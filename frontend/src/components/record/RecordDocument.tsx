/**
 * The involvement record as plain lists, one section per term. The student's own page, the print
 * view and the shared page all render this, so it has no controls. Each term starts a new page
 * when printed (see `.record-term` in index.css).
 */

import type React from "react";
import {
  clubRoleLabel,
  clubSpanLabel,
  formatRecordDay,
  formatTermRange,
  officerRoleLabel,
  officerRoleSpanLabel,
  termSummaryLabel,
} from "../../lib/record";
import type { InvolvementRecord, InvolvementTerm } from "../../types";
import { EmptyState } from "../common/EmptyState";

/** Props for {@link RecordDocument}. */
export interface RecordDocumentProps {
  /** The record to show, grouped by term. */
  record: Pick<InvolvementRecord, "terms">;
}

/**
 * Lists a record's terms, or an empty state when there is nothing on it yet.
 *
 * @param props - The record to show.
 * @returns The record body.
 */
export const RecordDocument: React.FC<RecordDocumentProps> = ({ record }) => {
  if (record.terms.length === 0) {
    return (
      <EmptyState
        title="Nothing on the record yet"
        description="Clubs you join and events you check in to will appear here."
      />
    );
  }
  return (
    <div className="space-y-8">
      {record.terms.map((term) => (
        <RecordTermSection key={term.id ?? "other"} term={term} />
      ))}
    </div>
  );
};

/** Props for {@link RecordTermSection}. */
interface RecordTermSectionProps {
  term: InvolvementTerm;
}

/**
 * One term: its name, dates and counts, then its clubs and its checked-in events.
 *
 * @param props - The term group.
 * @returns The term section.
 */
const RecordTermSection: React.FC<RecordTermSectionProps> = ({ term }) => {
  const headingId = `record-term-${term.id ?? "other"}`;
  const range = formatTermRange(term);

  return (
    <section aria-labelledby={headingId} className="record-term space-y-4">
      <div className="space-y-1">
        <h2 id={headingId} className="text-heading text-text">
          {term.name}
        </h2>
        <p className="text-small text-muted">
          {range ? `${range} · ` : ""}
          {termSummaryLabel(term)}
        </p>
      </div>

      {term.clubs.length > 0 && (
        <div className="space-y-2">
          <h3 className="text-small font-semibold text-text">Clubs</h3>
          <ul className="divide-y divide-border border-y border-border">
            {term.clubs.map((club) => (
              <li key={club.organization_slug} className="py-2.5">
                <p className="text-body font-semibold text-text">{club.organization_name}</p>
                <p className="text-small text-muted">
                  {clubRoleLabel(club)} · {clubSpanLabel(club)}
                </p>
              </li>
            ))}
          </ul>
        </div>
      )}

      {term.officer_roles.length > 0 && (
        <div className="space-y-2">
          <h3 className="text-small font-semibold text-text">Past officer roles</h3>
          <ul className="divide-y divide-border border-y border-border">
            {term.officer_roles.map((role) => (
              <li
                key={`${role.organization_slug}-${role.started_on}-${role.position_title}`}
                className="py-2.5"
              >
                <p className="text-body font-semibold text-text">{role.organization_name}</p>
                <p className="text-small text-muted">
                  {officerRoleLabel(role)} · {officerRoleSpanLabel(role)}
                </p>
              </li>
            ))}
          </ul>
        </div>
      )}

      {term.events.length > 0 && (
        <div className="space-y-2">
          <h3 className="text-small font-semibold text-text">Events attended</h3>
          <ul className="divide-y divide-border border-y border-border">
            {term.events.map((event) => (
              <li key={`${event.club_slug}-${event.starts_on}-${event.title}`} className="py-2.5">
                <p className="text-body font-semibold text-text">{event.title}</p>
                <p className="text-small text-muted">
                  {event.club_name} · {formatRecordDay(event.starts_on)}
                </p>
              </li>
            ))}
          </ul>
        </div>
      )}
    </section>
  );
};
