/**
 * Start a club: one form page at /club-applications/new (a new draft) or
 * /club-applications/:id (an existing draft, a sent application, or a founder's notice).
 */

import { MoveLeft } from "lucide-react";
import type React from "react";
import { useState } from "react";
import { Link, Navigate, useNavigate, useParams } from "react-router-dom";
import { useAuth } from "../../hooks/useAuth";
import {
  useAddClubFounder,
  useClubApplication,
  useClubApplications,
  useConfirmClubFounder,
  useSaveClubApplication,
  useSubmitClubApplication,
} from "../../hooks/useClubRegistration";
import { apiFormErrors, requestErrorMessage } from "../../lib/api";
import {
  applicationStatusLabel,
  founderStatusText,
  sendReadiness,
} from "../../lib/clubRegistration";
import { ORGANIZATION_CATEGORY_LABELS } from "../../lib/labels";
import { CLUB_SLUG_PATTERN, slugify } from "../../lib/utils";
import type { ClubApplication, ClubApplicationWrite, OrganizationCategory } from "../../types";
import { Alert } from "../common/Alert";
import { Button } from "../common/Button";
import { ForbiddenPage } from "../common/ForbiddenPage";
import { controlClassName, FormField } from "../common/FormField";
import { FormErrorSummary, FormFooter, FormSection } from "../common/FormParts";
import { Skeleton } from "../common/Skeleton";

/** Editable application fields, keyed as the write request body names them. */
interface ApplicationValues {
  proposed_name: string;
  proposed_slug: string;
  purpose: string;
  category: OrganizationCategory;
  advisor_name: string;
  advisor_email: string;
}

const EMPTY_VALUES: ApplicationValues = {
  proposed_name: "",
  proposed_slug: "",
  purpose: "",
  category: "academic",
  advisor_name: "",
  advisor_email: "",
};

const FORM_FIELDS: readonly string[] = Object.keys(EMPTY_VALUES);

/** Server error key, control id and label for the error summary, in form order. */
const FIELD_LABELS: readonly [string, string, string][] = [
  ["proposed_name", "club-application-name", "Club name"],
  ["proposed_slug", "club-application-slug", "Web address"],
  ["purpose", "club-application-purpose", "What the club does"],
  ["category", "club-application-category", "Category"],
  ["advisor_name", "club-application-advisor", "Advisor name"],
  ["advisor_email", "club-application-advisor-email", "Advisor email"],
];

const CATEGORY_OPTIONS = Object.keys(ORGANIZATION_CATEGORY_LABELS) as OrganizationCategory[];

/** Statuses in which a student's own application is still open and should be picked up. */
const OPEN_STATUSES = new Set(["draft", "changes_requested", "submitted"]);

/**
 * Copy an application's saved fields into the form.
 *
 * @param application - The saved application, or undefined for a new one.
 * @returns The values the form starts with.
 */
function valuesFrom(application: ClubApplication | undefined): ApplicationValues {
  if (!application) {
    return EMPTY_VALUES;
  }
  return {
    proposed_name: application.proposed_name,
    proposed_slug: application.proposed_slug,
    purpose: application.purpose,
    category: application.category,
    advisor_name: application.advisor_name,
    advisor_email: application.advisor_email,
  };
}

/**
 * Route entry: opens the student's open application, or the form for a new one.
 *
 * @returns The Start a club page.
 */
export const StartClubPage: React.FC = () => {
  const { applicationId } = useParams<{ applicationId: string }>();
  const { user, isLoading: authLoading } = useAuth();
  const applications = useClubApplications(!applicationId);
  const application = useClubApplication(applicationId);

  if (authLoading) {
    return <Skeleton className="h-96 w-full rounded-card" />;
  }

  if (!applicationId) {
    if (applications.isLoading) {
      return <Skeleton className="h-96 w-full rounded-card" />;
    }
    const mine = (applications.data?.results ?? []).find(
      (row) => row.is_submitter && OPEN_STATUSES.has(row.status),
    );
    if (mine) {
      return <Navigate to={`/club-applications/${mine.id}`} replace />;
    }
    if (user && !user.can_start_club) {
      return (
        <ForbiddenPage
          title="Starting a club is limited"
          description="Only campus staff can start a club application right now. Ask a campus administrator."
        />
      );
    }
    return <ApplicationForm key="new" />;
  }

  if (application.isLoading) {
    return <Skeleton className="h-96 w-full rounded-card" />;
  }
  if (application.isError || !application.data) {
    return (
      <div className="max-w-[640px] mx-auto space-y-4">
        <BackLink />
        <h1 className="text-title text-text">We could not find that application</h1>
        <p className="text-body text-muted">
          It may have been removed, or you may not be one of its founders.
        </p>
      </div>
    );
  }
  return <ApplicationForm key={application.data.id} application={application.data} />;
};

/**
 * Link back to the club directory.
 *
 * @returns The back link.
 */
const BackLink: React.FC = () => (
  <Link
    to="/"
    className="inline-flex items-center gap-1.5 text-small font-semibold text-muted hover:text-text transition-colors"
  >
    <MoveLeft className="w-4 h-4" aria-hidden="true" />
    <span>Back to Clubs</span>
  </Link>
);

/**
 * The application form with its status, founder notice, founder list and send action.
 *
 * @param props - The saved application, or nothing for a new draft.
 * @returns The form page.
 */
const ApplicationForm: React.FC<{ application?: ClubApplication }> = ({ application }) => {
  const navigate = useNavigate();
  const [values, setValues] = useState<ApplicationValues>(() => valuesFrom(application));
  // A saved slug is the club's address, so it no longer follows the name.
  const [slugEdited, setSlugEdited] = useState(Boolean(application));
  const [founderEmail, setFounderEmail] = useState("");
  const save = useSaveClubApplication();
  const submit = useSubmitClubApplication();
  const addFounder = useAddClubFounder();
  const confirm = useConfirmClubFounder();

  const id = application?.id;
  const editable = !application || application.can_edit;
  const failure = submit.error ?? save.error;
  const { fields, formError } = apiFormErrors(failure, FORM_FIELDS);
  const summaryErrors = FIELD_LABELS.flatMap(([key, controlId, label]) => {
    const message = fields[key];
    return message ? [{ id: controlId, label, message }] : [];
  });
  const readiness = application ? sendReadiness(application, values.purpose) : null;

  const update = <K extends keyof ApplicationValues>(key: K, value: ApplicationValues[K]) => {
    setValues((prev) => ({ ...prev, [key]: value }));
  };

  const handleNameChange = (name: string) => {
    setValues((prev) => ({
      ...prev,
      proposed_name: name,
      proposed_slug: slugEdited ? prev.proposed_slug : slugify(name),
    }));
  };

  const saveDraft = async (): Promise<ClubApplication | undefined> => {
    try {
      const saved = await save.mutateAsync({ id, data: { ...values } as ClubApplicationWrite });
      if (!id) {
        navigate(`/club-applications/${saved.id}`, { replace: true });
      }
      return saved;
    } catch {
      return undefined;
    }
  };

  const handleSave = (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    void saveDraft();
  };

  const handleSend = async () => {
    if (!id) {
      return;
    }
    try {
      await save.mutateAsync({ id, data: { ...values } as ClubApplicationWrite });
      await submit.mutateAsync(id);
    } catch {
      // The mutations keep the error, and the form shows it above the fields.
    }
  };

  const handleAddFounder = (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!id || !founderEmail.trim()) {
      return;
    }
    addFounder.mutate({ id, email: founderEmail.trim() }, { onSuccess: () => setFounderEmail("") });
  };

  const heading = application ? application.proposed_name || "Club application" : "Start a club";

  return (
    <div className="max-w-[640px] mx-auto space-y-6">
      <BackLink />

      <div className="space-y-2">
        <h1 className="text-title text-text">{heading}</h1>
        {application ? (
          <p className="text-body text-muted">
            Status:{" "}
            <span className="font-semibold text-text">
              {applicationStatusLabel(application.status)}
            </span>
          </p>
        ) : (
          <p className="text-body text-muted">
            Tell staff about your club. Your founders confirm it, then staff review it.
          </p>
        )}
      </div>

      {application?.can_confirm && (
        <Alert
          variant="info"
          title="Confirm you're a founder"
          action={
            <Button
              type="button"
              variant="primary"
              isLoading={confirm.isPending}
              onClick={() => confirm.mutate(application.id)}
            >
              Confirm you're a founder
            </Button>
          }
        >
          {`You're named as a founder of ${application.proposed_name}. Confirm to back this club.`}
        </Alert>
      )}

      {application?.status === "submitted" && (
        <Alert variant="info" title="Sent for review">
          Staff will decide soon. You can't change the application while staff review it.
        </Alert>
      )}
      {application?.status === "changes_requested" && (
        <Alert variant="warning" title="Staff asked for changes">
          {application.review_comment || "Update the application and send it again."}
        </Alert>
      )}
      {application?.status === "declined" && (
        <Alert variant="warning" title="Not approved">
          {application.review_comment || "Staff did not approve this club."}
        </Alert>
      )}
      {application?.status === "approved" && (
        <Alert
          variant="success"
          title="Approved"
          action={
            application.club_slug ? (
              <Link
                to={`/clubs/${application.club_slug}`}
                className="inline-flex min-h-11 items-center font-semibold text-link underline-offset-4 hover:underline"
              >
                Open the club
              </Link>
            ) : undefined
          }
        >
          Your club is on Engage. You are its first officer.
        </Alert>
      )}

      <form onSubmit={handleSave} className="space-y-8" noValidate>
        <FormErrorSummary errors={summaryErrors} formError={formError ?? undefined} />

        <fieldset disabled={!editable} className="min-w-0 space-y-8">
          <FormSection legend="The club">
            <FormField id="club-application-name" label="Club name" error={fields.proposed_name}>
              {(a11y) => (
                <input
                  {...a11y}
                  type="text"
                  required
                  maxLength={255}
                  value={values.proposed_name}
                  onChange={(e) => handleNameChange(e.target.value)}
                  className={controlClassName}
                />
              )}
            </FormField>

            <FormField
              id="club-application-slug"
              label="Web address"
              hint={`Your club will be at /clubs/${values.proposed_slug || "club-name"}`}
              error={fields.proposed_slug}
            >
              {(a11y) => (
                <input
                  {...a11y}
                  type="text"
                  required
                  maxLength={120}
                  pattern={CLUB_SLUG_PATTERN}
                  title="Use letters, numbers, hyphens or underscores."
                  value={values.proposed_slug}
                  onChange={(e) => {
                    setSlugEdited(true);
                    update("proposed_slug", e.target.value);
                  }}
                  className={controlClassName}
                />
              )}
            </FormField>

            <FormField
              id="club-application-purpose"
              label="What the club does"
              hint="A few sentences that staff and students will read."
              error={fields.purpose}
            >
              {(a11y) => (
                <textarea
                  {...a11y}
                  rows={4}
                  maxLength={2000}
                  value={values.purpose}
                  onChange={(e) => update("purpose", e.target.value)}
                  className={controlClassName}
                />
              )}
            </FormField>

            <FormField id="club-application-category" label="Category" error={fields.category}>
              {(a11y) => (
                <select
                  {...a11y}
                  value={values.category}
                  onChange={(e) => update("category", e.target.value as OrganizationCategory)}
                  className={controlClassName}
                >
                  {CATEGORY_OPTIONS.map((value) => (
                    <option key={value} value={value}>
                      {ORGANIZATION_CATEGORY_LABELS[value]}
                    </option>
                  ))}
                </select>
              )}
            </FormField>
          </FormSection>

          <FormSection legend="Advisor">
            <FormField
              id="club-application-advisor"
              label="Advisor name"
              optional
              error={fields.advisor_name}
            >
              {(a11y) => (
                <input
                  {...a11y}
                  type="text"
                  maxLength={255}
                  value={values.advisor_name}
                  onChange={(e) => update("advisor_name", e.target.value)}
                  className={controlClassName}
                />
              )}
            </FormField>

            <FormField
              id="club-application-advisor-email"
              label="Advisor email"
              optional
              error={fields.advisor_email}
            >
              {(a11y) => (
                <input
                  {...a11y}
                  type="email"
                  maxLength={254}
                  value={values.advisor_email}
                  onChange={(e) => update("advisor_email", e.target.value)}
                  className={controlClassName}
                />
              )}
            </FormField>
          </FormSection>
        </fieldset>

        {editable ? (
          <FormFooter
            note={
              application
                ? "Saving keeps your draft. Nothing is sent until you choose Send for review."
                : "Save the draft to add founders."
            }
          >
            <Button type="submit" variant="secondary" isLoading={save.isPending}>
              Save draft
            </Button>
            {application && (
              <Button
                type="button"
                variant="primary"
                disabled={!readiness?.ready}
                isLoading={submit.isPending}
                onClick={() => void handleSend()}
              >
                Send for review
              </Button>
            )}
          </FormFooter>
        ) : (
          <p className="text-small text-muted">
            Only the person who started this application can change it.
          </p>
        )}
      </form>

      {application && editable && readiness && !readiness.ready && (
        <ul
          className="list-disc space-y-1 pl-5 text-small text-muted"
          aria-label="Before you can send"
        >
          {readiness.reasons.map((reason) => (
            <li key={reason}>{reason}</li>
          ))}
        </ul>
      )}

      {application && (
        <section aria-labelledby="club-founders-heading" className="space-y-4">
          <h2 id="club-founders-heading" className="text-heading text-text">
            Founders
          </h2>
          <p className="text-small text-muted">
            {`${application.confirmed_founder_count} of ${application.minimum_founders} confirmed. `}
            A club needs at least {application.minimum_founders} confirmed founders, including you.
          </p>
          <ul className="divide-y divide-border rounded-card border border-border bg-surface">
            {application.founders.map((founder) => (
              <li
                key={founder.id}
                className="flex flex-wrap items-center justify-between gap-2 px-4 py-3"
              >
                <span className="text-body text-text">
                  {founder.display_name}
                  {founder.is_me ? " (you)" : ""}
                </span>
                <span className="text-small text-muted">{founderStatusText(founder)}</span>
              </li>
            ))}
          </ul>

          {editable && (
            <form onSubmit={handleAddFounder} className="space-y-3" aria-label="Add a founder">
              <FormField
                id="club-application-founder-email"
                label="Founder's email"
                hint="Use the email they sign in with. They must have signed in to Engage once."
                error={addFounder.error ? requestErrorMessage(addFounder.error) : undefined}
              >
                {(a11y) => (
                  <input
                    {...a11y}
                    type="email"
                    value={founderEmail}
                    disabled={!id}
                    onChange={(e) => setFounderEmail(e.target.value)}
                    className={controlClassName}
                  />
                )}
              </FormField>
              <Button
                type="submit"
                variant="secondary"
                disabled={!id || !founderEmail.trim()}
                isLoading={addFounder.isPending}
              >
                Add founder
              </Button>
            </form>
          )}
        </section>
      )}
    </div>
  );
};
