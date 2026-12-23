/**
 * Overview tab of a club profile: about text, contact links, how a course space gets its
 * members, and the club's officers.
 */

import { ExternalLink, Globe, Mail, MessageCircle } from "lucide-react";
import type React from "react";
import { termEndLabel } from "../../lib/officerPositions";
import { safeHttpUrl } from "../../lib/url";
import type { Organization, PublicMember } from "../../types";
import { EmptyState } from "../common/EmptyState";
import { Skeleton } from "../common/Skeleton";
import { CourseSpaceMembership } from "./CourseSpaceSections";
import { getMemberName } from "./memberName";

/** Props for {@link ClubOverview}. */
export interface ClubOverviewProps {
  organization: Organization;
  /** Officers to list, or null when the viewer may not see the roster (course spaces). */
  officers: PublicMember[] | null;
  isLoadingOfficers: boolean;
  /** Show when each officer's seat ends. Only officers and campus staff see this. */
  showTermEnd?: boolean;
}

/**
 * Read-only club summary every viewer can see.
 *
 * @param props - The club and its officers.
 * @returns The Overview tab panel content.
 */
export const ClubOverview: React.FC<ClubOverviewProps> = ({
  organization,
  officers,
  isLoadingOfficers,
  showTermEnd = false,
}) => {
  const isCourseSpace = organization.kind === "course_space";
  const safeWebsiteUrl = safeHttpUrl(organization.website_url);
  // Only https links the browser may open; a saved link that fails this check is left out.
  const clubLinks = (organization.links ?? []).flatMap((link) => {
    const href = safeHttpUrl(link.url);
    return href ? [{ label: link.label, href }] : [];
  });
  // Present only for an active member, officer or campus staff, so this is the viewer's own copy.
  const groupChatHref = safeHttpUrl(organization.member_chat_url);
  return (
    <div className="space-y-8">
      {isCourseSpace && <CourseSpaceMembership organization={organization} />}

      <section aria-labelledby="club-about-heading">
        <h2 id="club-about-heading" className="text-heading text-text">
          About
        </h2>
        {organization.description ? (
          <p className="mt-2 max-w-prose whitespace-pre-line text-body text-text">
            {organization.description}
          </p>
        ) : (
          <p className="mt-2 text-body text-muted">This club has not added a description yet.</p>
        )}
        {(organization.contact_email ||
          safeWebsiteUrl ||
          clubLinks.length > 0 ||
          groupChatHref) && (
          <ul className="mt-3 flex flex-wrap gap-x-6 gap-y-1 text-body">
            {organization.contact_email && (
              <li>
                <a
                  href={`mailto:${organization.contact_email}`}
                  className="inline-flex min-h-11 items-center gap-1.5 text-link hover:underline"
                >
                  <Mail className="size-4" aria-hidden="true" />
                  {organization.contact_email}
                </a>
              </li>
            )}
            {safeWebsiteUrl && (
              <li>
                <a
                  href={safeWebsiteUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex min-h-11 items-center gap-1.5 text-link hover:underline"
                >
                  <Globe className="size-4" aria-hidden="true" />
                  Website
                  <ExternalLink className="size-4" aria-hidden="true" />
                  <span className="sr-only">(opens in a new tab)</span>
                </a>
              </li>
            )}
            {clubLinks.map((link, index) => (
              // biome-ignore lint/suspicious/noArrayIndexKey: two links may have the same name and address.
              <li key={index}>
                <a
                  href={link.href}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex min-h-11 items-center gap-1.5 text-link hover:underline"
                >
                  <ExternalLink className="size-4" aria-hidden="true" />
                  {link.label}
                  <span className="sr-only">(opens in a new tab)</span>
                </a>
              </li>
            ))}
            {groupChatHref && (
              <li>
                <a
                  href={groupChatHref}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex min-h-11 items-center gap-1.5 text-link hover:underline"
                >
                  <MessageCircle className="size-4" aria-hidden="true" />
                  Group chat
                  <span className="sr-only">(opens in a new tab)</span>
                </a>
                <span className="block text-small text-muted">Only members see this link.</span>
              </li>
            )}
          </ul>
        )}
      </section>

      {officers && (
        <section aria-labelledby="club-officers-heading">
          <h2 id="club-officers-heading" className="text-heading text-text">
            Officers
          </h2>
          {isLoadingOfficers ? (
            <div role="status" aria-busy="true" className="mt-3 space-y-2">
              <span className="sr-only">Loading officers</span>
              <Skeleton className="h-11 w-full" />
            </div>
          ) : officers.length > 0 ? (
            <ul className="mt-2 border-t border-border">
              {officers.map((officer) => (
                <li
                  key={officer.id}
                  className="flex min-h-(--row-height) flex-col justify-center border-b border-border py-2"
                >
                  <span className="text-subheading text-text">{getMemberName(officer)}</span>
                  <span className="text-small text-muted">
                    {officer.officer_title || "Officer"}
                  </span>
                  {showTermEnd && termEndLabel(officer.term_ends_on) && (
                    <span className="text-small text-muted">
                      {termEndLabel(officer.term_ends_on)}
                    </span>
                  )}
                  {officer.has_signed_in === false && (
                    <span className="text-small text-muted">Not signed in yet</span>
                  )}
                </li>
              ))}
            </ul>
          ) : (
            <EmptyState
              variant="inline"
              title="No officers listed yet."
              description="Officers appear here once the club names them."
            />
          )}
        </section>
      )}
    </div>
  );
};
