/**
 * The "Co-hosts" part of the officer tools. Everyone who runs the event sees which clubs co-host
 * it. The hosting club's officers and staff also search the active clubs to add or remove one.
 */

import type React from "react";
import { useId, useMemo, useState } from "react";
import { useDebouncedValue } from "../../hooks/useDebouncedValue";
import { useAddCoHost, useRemoveCoHost } from "../../hooks/useEvents";
import { useOrganizations } from "../../hooks/useOrganizations";
import { coHostCandidates, joinNames } from "../../lib/eventReview";
import type { CampusEvent } from "../../types";
import { Alert } from "../common/Alert";
import { Button } from "../common/Button";
import { Input } from "../common/Input";

/** Props for {@link CoHostEditor}. */
export interface CoHostEditorProps {
  /** The event whose co-hosts are shown. Its detail carries `co_hosts`. */
  event: CampusEvent;
  /** Whether the viewer may add or remove co-hosts: the hosting club's officers and staff. */
  canEdit: boolean;
}

/**
 * Lists the co-hosting clubs of an event and, when `canEdit` is set, lets the viewer add active
 * clubs to it or remove the ones already there.
 *
 * @param props - The event and whether the viewer may edit its co-hosts.
 * @returns The co-hosts section.
 */
export const CoHostEditor: React.FC<CoHostEditorProps> = ({ event, canEdit }) => {
  const headingId = useId();
  const searchId = useId();
  const [query, setQuery] = useState("");
  const searchText = useDebouncedValue(query.trim(), 250);
  const coHosts = event.co_hosts ?? [];
  const addMutation = useAddCoHost();
  const removeMutation = useRemoveCoHost();
  const directory = useOrganizations({ q: searchText || undefined });
  const clubs = useMemo(
    () => directory.data?.pages.flatMap((page) => page.results) ?? [],
    [directory.data],
  );
  const candidates = coHostCandidates(
    clubs,
    event.organization.id,
    coHosts.map((club) => club.id),
  );
  const busy = addMutation.isPending || removeMutation.isPending;

  return (
    <section aria-labelledby={headingId} className="space-y-2">
      <p id={headingId} className="text-small text-muted">
        Co-hosts
      </p>
      {coHosts.length === 0 ? (
        <p className="text-body text-text">No other clubs co-host this event.</p>
      ) : (
        <>
          <p className="text-body text-text">With {joinNames(coHosts.map((club) => club.name))}.</p>
          {canEdit && (
            <ul className="space-y-1">
              {coHosts.map((club) => (
                <li key={club.id} className="flex items-center justify-between gap-2">
                  <span className="text-body text-text">{club.name}</span>
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={busy}
                    aria-label={`Remove ${club.name} as co-host`}
                    isLoading={
                      removeMutation.isPending &&
                      removeMutation.variables?.organizationId === club.id
                    }
                    onClick={() =>
                      removeMutation.mutate({ eventId: event.id, organizationId: club.id })
                    }
                  >
                    Remove
                  </Button>
                </li>
              ))}
            </ul>
          )}
        </>
      )}

      {canEdit && (
        <div className="space-y-2 pt-2">
          <label htmlFor={searchId} className="block text-small text-muted">
            Add a club
          </label>
          <Input
            id={searchId}
            type="search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            onClear={() => setQuery("")}
            placeholder="Search active clubs"
            autoComplete="off"
          />
          {directory.isPending && <p className="text-small text-muted">Loading clubs…</p>}
          {!directory.isPending && candidates.length === 0 && (
            <p className="text-small text-muted">
              {searchText ? "No clubs match that name." : "No other clubs to add."}
            </p>
          )}
          {candidates.length > 0 && (
            <ul aria-label="Clubs you can add" className="divide-y divide-border">
              {candidates.map((club) => (
                <li key={club.id} className="flex items-center justify-between gap-2 py-2">
                  <span className="min-w-0 truncate text-body text-text">{club.name}</span>
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={busy}
                    aria-label={`Add ${club.name} as co-host`}
                    isLoading={
                      addMutation.isPending && addMutation.variables?.organizationId === club.id
                    }
                    onClick={() =>
                      addMutation.mutate({ eventId: event.id, organizationId: club.id })
                    }
                  >
                    Add
                  </Button>
                </li>
              ))}
            </ul>
          )}
          {addMutation.isError && <Alert variant="danger">{addMutation.error.message}</Alert>}
          {removeMutation.isError && <Alert variant="danger">{removeMutation.error.message}</Alert>}
        </div>
      )}
    </section>
  );
};
