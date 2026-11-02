/**
 * Staff form for creating a campus club at /manage/clubs/new.
 */

import { MoveLeft, Save } from "lucide-react";
import type React from "react";
import { useEffect, useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { useCreateOrganization } from "../../hooks/useOrganizations";
import { apiFormErrors } from "../../lib/api";
import { ORGANIZATION_CATEGORY_LABELS } from "../../lib/labels";
import { slugify } from "../../lib/utils";
import type {
  OrganizationCategory,
  OrganizationMembershipPolicy,
  OrganizationVisibility,
  OrganizationWrite,
} from "../../types";
import { Button } from "../common/Button";
import { controlClassName, FormField } from "../common/FormField";

/** Editable club fields; keys match the OrganizationWrite request body. */
interface ClubFormValues {
  name: string;
  slug: string;
  category: OrganizationCategory;
  tagline: string;
  description: string;
  contact_email: string;
  website_url: string;
  visibility: OrganizationVisibility;
  membership_policy: OrganizationMembershipPolicy;
}

const INITIAL_VALUES: ClubFormValues = {
  name: "",
  slug: "",
  category: "academic",
  tagline: "",
  description: "",
  contact_email: "",
  website_url: "",
  visibility: "listed",
  membership_policy: "open",
};

const FORM_FIELDS: readonly string[] = Object.keys(INITIAL_VALUES);

const CATEGORY_OPTIONS = Object.keys(ORGANIZATION_CATEGORY_LABELS) as OrganizationCategory[];

const VISIBILITY_OPTIONS: { value: OrganizationVisibility; label: string }[] = [
  { value: "listed", label: "Listed in the directory" },
  { value: "unlisted", label: "Unlisted" },
];

const VISIBILITY_HINT =
  "Listed clubs appear in the directory. Unlisted clubs are visible to their members only.";

const MEMBERSHIP_OPTIONS: { value: OrganizationMembershipPolicy; label: string }[] = [
  { value: "open", label: "Open to everyone" },
  { value: "approval", label: "Approval required" },
  { value: "closed", label: "Closed to new members" },
];

const MEMBERSHIP_HINT =
  "With approval, officers review each request. When closed, nobody can join.";

/**
 * Creates a campus organization and opens its profile on success. Server errors are mapped to
 * the field they name; anything else is shown once above the form.
 *
 * @returns Club creation form page.
 */
export const CreateClubPage: React.FC = () => {
  const navigate = useNavigate();
  const formRef = useRef<HTMLFormElement>(null);
  const [values, setValues] = useState<ClubFormValues>(INITIAL_VALUES);
  // The slug follows the name until the user types their own, so a hand-edited slug survives.
  const [slugEdited, setSlugEdited] = useState(false);
  const createMutation = useCreateOrganization();
  const { fields, formError } = apiFormErrors(createMutation.error, FORM_FIELDS);

  // Move focus to the first rejected field after each failed submit.
  useEffect(() => {
    if (createMutation.error) {
      formRef.current?.querySelector<HTMLElement>("[aria-invalid='true']")?.focus();
    }
  }, [createMutation.error]);

  const update = <K extends keyof ClubFormValues>(key: K, value: ClubFormValues[K]) => {
    setValues((prev) => ({ ...prev, [key]: value }));
  };

  const handleNameChange = (name: string) => {
    setValues((prev) => ({ ...prev, name, slug: slugEdited ? prev.slug : slugify(name) }));
  };

  const handleSubmit = (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const payload: OrganizationWrite = { ...values };
    createMutation.mutate(payload, {
      onSuccess: (organization) => {
        navigate(`/clubs/${organization.slug}`);
      },
    });
  };

  return (
    <div className="max-w-2xl mx-auto space-y-6">
      <Link
        to="/"
        className="inline-flex items-center gap-1.5 text-xs font-semibold text-stone-500 hover:text-stone-900 dark:text-stone-400 dark:hover:text-stone-100 transition-colors"
      >
        <MoveLeft className="w-4 h-4" aria-hidden="true" />
        <span>Back to Clubs</span>
      </Link>

      <div className="space-y-2">
        <h1 className="text-2xl sm:text-3xl font-extrabold text-stone-900 dark:text-stone-50 tracking-tight">
          New club
        </h1>
        <p className="text-sm text-stone-500 dark:text-stone-400">
          Create a campus organization. Its visibility controls who can find it in the directory.
        </p>
      </div>

      <form
        ref={formRef}
        onSubmit={handleSubmit}
        className="rounded-3xl bg-white dark:bg-stone-900 border border-stone-200/90 dark:border-stone-800 shadow-md p-6 sm:p-8 space-y-6"
      >
        {formError && (
          <div
            role="alert"
            className="rounded-2xl border border-rose-200 dark:border-rose-900/60 bg-rose-50 dark:bg-rose-950/40 px-4 py-3 text-sm text-rose-700 dark:text-rose-300"
          >
            {formError}
          </div>
        )}

        <FormField id="club-name" label="Club name" error={fields.name}>
          {(a11y) => (
            <input
              {...a11y}
              type="text"
              required
              maxLength={255}
              value={values.name}
              onChange={(e) => handleNameChange(e.target.value)}
              placeholder="Name of the organization"
              className={controlClassName}
            />
          )}
        </FormField>

        <FormField
          id="club-slug"
          label="Web address"
          hint={`Shown in the club's link: /clubs/${values.slug || "club-name"}`}
          error={fields.slug}
        >
          {(a11y) => (
            <input
              {...a11y}
              type="text"
              required
              maxLength={120}
              pattern="[-a-zA-Z0-9_]+"
              title="Use letters, numbers, hyphens or underscores."
              value={values.slug}
              onChange={(e) => {
                setSlugEdited(true);
                update("slug", e.target.value);
              }}
              className={controlClassName}
            />
          )}
        </FormField>

        <div className="grid grid-cols-1 sm:grid-cols-2 gap-5">
          <FormField id="club-category" label="Category" error={fields.category}>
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

          <FormField
            id="club-contact-email"
            label="Contact email"
            optional
            error={fields.contact_email}
          >
            {(a11y) => (
              <input
                {...a11y}
                type="email"
                maxLength={254}
                value={values.contact_email}
                onChange={(e) => update("contact_email", e.target.value)}
                placeholder="club@campus.edu"
                className={controlClassName}
              />
            )}
          </FormField>
        </div>

        <FormField
          id="club-tagline"
          label="Tagline"
          optional
          hint="One line shown on club cards."
          error={fields.tagline}
        >
          {(a11y) => (
            <input
              {...a11y}
              type="text"
              maxLength={255}
              value={values.tagline}
              onChange={(e) => update("tagline", e.target.value)}
              placeholder="Building autonomous rovers and drones"
              className={controlClassName}
            />
          )}
        </FormField>

        <FormField id="club-description" label="Description" optional error={fields.description}>
          {(a11y) => (
            <textarea
              {...a11y}
              rows={5}
              value={values.description}
              onChange={(e) => update("description", e.target.value)}
              placeholder="Meetings, mission, projects and activities"
              className={`${controlClassName} resize-y`}
            />
          )}
        </FormField>

        <FormField id="club-website" label="Website" optional error={fields.website_url}>
          {(a11y) => (
            <input
              {...a11y}
              type="url"
              maxLength={500}
              value={values.website_url}
              onChange={(e) => update("website_url", e.target.value)}
              placeholder="https://"
              className={controlClassName}
            />
          )}
        </FormField>

        <div className="grid grid-cols-1 sm:grid-cols-2 gap-5">
          <FormField
            id="club-visibility"
            label="Visibility"
            hint={VISIBILITY_HINT}
            error={fields.visibility}
          >
            {(a11y) => (
              <select
                {...a11y}
                value={values.visibility}
                onChange={(e) => update("visibility", e.target.value as OrganizationVisibility)}
                className={controlClassName}
              >
                {VISIBILITY_OPTIONS.map((option) => (
                  <option key={option.value} value={option.value}>
                    {option.label}
                  </option>
                ))}
              </select>
            )}
          </FormField>

          <FormField
            id="club-membership"
            label="Joining"
            hint={MEMBERSHIP_HINT}
            error={fields.membership_policy}
          >
            {(a11y) => (
              <select
                {...a11y}
                value={values.membership_policy}
                onChange={(e) =>
                  update("membership_policy", e.target.value as OrganizationMembershipPolicy)
                }
                className={controlClassName}
              >
                {MEMBERSHIP_OPTIONS.map((option) => (
                  <option key={option.value} value={option.value}>
                    {option.label}
                  </option>
                ))}
              </select>
            )}
          </FormField>
        </div>

        <div className="pt-5 border-t border-stone-100 dark:border-stone-800 flex items-center justify-end gap-2.5">
          <Button type="button" variant="outline" size="sm" onClick={() => navigate("/")}>
            Cancel
          </Button>
          <Button
            type="submit"
            variant="primary"
            size="sm"
            isLoading={createMutation.isPending}
            className="gap-1.5"
          >
            <Save className="w-3.5 h-3.5" aria-hidden="true" />
            <span>Create club</span>
          </Button>
        </div>
      </form>
    </div>
  );
};
