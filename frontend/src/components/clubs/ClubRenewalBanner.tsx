/**
 * Renewal banner on a club profile, shown to its officers and campus staff. It says whether the
 * renewal window for the current term is open and what the club's renewal stands at. An officer
 * confirms the officers are up to date and sends the renewal from here.
 */

import type React from "react";
import { useState } from "react";
import { useClubRenewal, useSubmitClubRenewal } from "../../hooks/useClubRegistration";
import { requestErrorMessage } from "../../lib/api";
import { renewalBanner, renewalHeading } from "../../lib/clubRegistration";
import { Alert } from "../common/Alert";
import { Button } from "../common/Button";

/** Props for {@link ClubRenewalBanner}. */
export interface ClubRenewalBannerProps {
  /** The club's web address, which the renewal endpoint is keyed by. */
  slug: string;
}

/**
 * Show the renewal state for a club and, when an officer may act, the confirm-and-send form.
 *
 * @param props - The club's web address.
 * @returns The banner, or nothing when there is no renewal to talk about.
 */
export const ClubRenewalBanner: React.FC<ClubRenewalBannerProps> = ({ slug }) => {
  const renewal = useClubRenewal(slug, true);
  const submit = useSubmitClubRenewal(slug);
  const [confirmed, setConfirmed] = useState(false);

  if (!renewal.data) {
    return null;
  }
  const banner = renewalBanner(renewal.data);

  if (banner.kind === "none") {
    return null;
  }
  if (banner.kind === "inactive") {
    return (
      <Alert variant="warning" title="This club is inactive">
        It did not renew for the current term, so it is hidden from the directory. Its information
        is kept, and renewals reopen each term.
      </Alert>
    );
  }
  if (banner.kind === "open_waiting") {
    return (
      <Alert variant="info" title={renewalHeading(banner.termName)}>
        The renewal window is open. The officers have not sent the renewal yet.
      </Alert>
    );
  }
  if (banner.kind === "submitted") {
    return (
      <Alert variant="info" title={`Renewal for ${banner.termName} sent`}>
        Staff will review it. The club stays as it is until then.
      </Alert>
    );
  }
  if (banner.kind === "approved") {
    return (
      <Alert variant="success" title={`${banner.termName} renewal approved`}>
        The club is renewed for this term.
      </Alert>
    );
  }

  const termName = banner.termName;
  const isDeclined = banner.kind === "declined";
  const canSubmit = banner.kind === "ask" || (banner.kind === "declined" && banner.canSubmit);
  if (!canSubmit) {
    return null;
  }
  const deadline = banner.kind === "ask" ? banner.deadline : null;
  const lapsed = banner.kind === "ask" && banner.lapsed;

  return (
    <section
      aria-labelledby="club-renewal-heading"
      className="space-y-4 rounded-card border border-border bg-surface p-4 sm:p-5"
    >
      <div className="space-y-1">
        <h2 id="club-renewal-heading" className="text-heading text-text">
          {renewalHeading(termName)}
        </h2>
        {isDeclined ? (
          <Alert variant="warning" title="Renewal not approved">
            {banner.kind === "declined" ? banner.comment : ""}
          </Alert>
        ) : null}
        <p className="text-body text-muted">
          {lapsed
            ? "This club is inactive. Send the renewal to make it active again."
            : "Confirm that the officers are up to date, then send the renewal."}
          {deadline ? ` Send it by ${deadline}.` : ""}
        </p>
      </div>

      <label className="flex min-h-11 items-center gap-3 text-body text-text">
        <input
          type="checkbox"
          checked={confirmed}
          onChange={(event) => setConfirmed(event.target.checked)}
          className="h-5 w-5 accent-primary"
        />
        <span>Officers are up to date</span>
      </label>

      {submit.error ? (
        <Alert variant="danger" title="The renewal was not sent">
          {requestErrorMessage(submit.error)}
        </Alert>
      ) : null}

      <Button
        type="button"
        variant="primary"
        disabled={!confirmed}
        isLoading={submit.isPending}
        onClick={() => submit.mutate()}
      >
        {isDeclined ? "Send renewal again" : "Submit renewal"}
      </Button>
    </section>
  );
};
