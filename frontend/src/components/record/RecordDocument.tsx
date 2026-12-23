/**
 * The involvement record as plain lists, one section per term. The student's own page, the print
 * view and the shared page all render this, so it has no controls. Each term starts a new page
 * when printed (see `.record-term` in index.css).
 */

import type React from "react";
import {
  badgeIssuedLabel,
  clubRoleLabel,
  clubSpanLabel,
  formatRecordDay,
  formatTermRange,
  officerRoleLabel,
  officerRoleSpanLabel,
  termSummaryLabel,
} from "../../lib/record";
import { safeAssetUrl } from "../../lib/url";
import type { InvolvementBadge, PublicInvolvementRecord, PublicInvolvementTerm } from "../../types";
import { EmptyState } from "../common/EmptyState";

/** Props for {@link RecordDocument}. */
export interface RecordDocumentProps {
  /** The record: its badges, its terms, then its imports. A shared record has no club slugs. */
  record: Pick<PublicInvolvementRecord, "badges" | "terms" | "imported">;
}

/**
 * Lists a record's badges, terms and imported history, or an empty state when it has none.
 *
 * @param props - The record to show.
 * @returns The record body.
 */
export const RecordDocument: React.FC<RecordDocumentProps> = ({ record }) => {
  if (record.terms.length === 0 && record.badges.length === 0 && record.imported.length === 0) {
    return (
      <EmptyState
        title="Nothing on the record yet"
        description="Clubs you join, events you check in to and badges you earn will appear here."
      />
    );
  }
  return (
    <div className="space-y-8">
      {record.badges.length > 0 && <RecordBadgesSection badges={record.badges} />}
      {record.terms.map((term) => (
        <RecordTermSection key={term.id ?? "other"} term={term} />
      ))}
      {record.imported.map((history, index) => (
        <RecordImportSection
          key={history.source_label}
          headingId={`record-import-${index}`}
          history={history}
        />
      ))}
    </div>
  );
};

/** Props for {@link RecordBadgesSection}. */
interface RecordBadgesSectionProps {
  badges: InvolvementBadge[];
}

/**
 * The badges a student has earned. An image is shown when the badge has one, and the name and
 * issuer are always shown in text, so a badge without an image still reads plainly.
 *
 * @param props - The badges to list, oldest first.
 * @returns The badges section.
 */
const RecordBadgesSection: React.FC<RecordBadgesSectionProps> = ({ badges }) => {
  return (
    <section aria-labelledby="record-badges" className="space-y-4">
      <h2 id="record-badges" className="text-heading text-text">
        Badges
      </h2>
      <ul className="divide-y divide-border border-y border-border">
        {badges.map((badge) => {
          const imageUrl = safeAssetUrl(badge.image_url);
          return (
            <li key={badge.id} className="flex items-start gap-3 py-2.5">
              {imageUrl && (
                <img
                  src={imageUrl}
                  alt=""
                  width={40}
                  height={40}
                  loading="lazy"
                  className="size-10 shrink-0 rounded-control object-contain"
                />
              )}
              <div className="min-w-0 space-y-0.5">
                <p className="text-body font-semibold text-text">{badge.name}</p>
                <p className="text-small text-muted">{badgeIssuedLabel(badge)}</p>
                {badge.description && <p className="text-small text-muted">{badge.description}</p>}
              </div>
            </li>
          );
        })}
      </ul>
    </section>
  );
};

/** Props for {@link RecordTermSection}. */
interface RecordTermSectionProps {
  term: PublicInvolvementTerm;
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

      <RecordClubs clubs={term.clubs} />

      {term.officer_roles.length > 0 && (
        <div className="space-y-2">
          <h3 className="text-small font-semibold text-text">Past officer roles</h3>
          <ul className="divide-y divide-border border-y border-border">
            {term.officer_roles.map((role) => (
              <li
                key={`${role.organization_name}-${role.started_on}-${role.position_title}`}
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

      <RecordEvents events={term.events} />
    </section>
  );
};

/** Props for {@link RecordImportSection}. */
interface RecordImportSectionProps {
  headingId: string;
  /** Clubs and events that came from one other system. */
  history: PublicInvolvementRecord["imported"][number];
}

/**
 * Clubs and events from another system. They are apart from the terms, because Engage did not see
 * them happen.
 *
 * @param props - The history from one system.
 * @returns The section, with a note that Engage did not verify it.
 */
const RecordImportSection: React.FC<RecordImportSectionProps> = ({ headingId, history }) => (
  <section aria-labelledby={headingId} className="space-y-4">
    <div className="space-y-1">
      <h2 id={headingId} className="text-heading text-text">
        Imported from {history.source_label || "another system"}
      </h2>
      <p className="text-small text-muted">
        This history comes from another system. Engage did not verify it.
      </p>
    </div>
    <RecordClubs clubs={history.clubs} />
    <RecordEvents events={history.events} />
  </section>
);

/**
 * Clubs with the role and the day of joining.
 *
 * @param props - The clubs to list.
 * @returns The list with its heading, or nothing without clubs.
 */
const RecordClubs: React.FC<{ clubs: PublicInvolvementTerm["clubs"] }> = ({ clubs }) => {
  if (clubs.length === 0) return null;
  return (
    <div className="space-y-2">
      <h3 className="text-small font-semibold text-text">Clubs</h3>
      <ul className="divide-y divide-border border-y border-border">
        {clubs.map((club) => (
          <li key={`${club.organization_name}-${club.joined_on}`} className="py-2.5">
            <p className="text-body font-semibold text-text">{club.organization_name}</p>
            <p className="text-small text-muted">
              {clubRoleLabel(club)} · {clubSpanLabel(club)}
            </p>
          </li>
        ))}
      </ul>
    </div>
  );
};

/**
 * Attended events with the club and the day.
 *
 * @param props - The events to list.
 * @returns The list with its heading, or nothing without events.
 */
const RecordEvents: React.FC<{ events: PublicInvolvementTerm["events"] }> = ({ events }) => {
  if (events.length === 0) return null;
  return (
    <div className="space-y-2">
      <h3 className="text-small font-semibold text-text">Events attended</h3>
      <ul className="divide-y divide-border border-y border-border">
        {events.map((event) => (
          <li key={`${event.club_name}-${event.starts_on}-${event.title}`} className="py-2.5">
            <p className="text-body font-semibold text-text">{event.title}</p>
            <p className="text-small text-muted">
              {event.club_name} · {formatRecordDay(event.starts_on)}
            </p>
          </li>
        ))}
      </ul>
    </div>
  );
};
