/**
 * Club directory: one searchable, filterable list of clubs with infinite pagination.
 */

import type React from "react";
import { useId, useState } from "react";
import { Link } from "react-router-dom";
import { useCourseContext } from "../../context/CourseContext";
import { useAuth } from "../../hooks/useAuth";
import { useDebouncedValue } from "../../hooks/useDebouncedValue";
import { useOrganizations } from "../../hooks/useOrganizations";
import { ORGANIZATION_CATEGORY_LABELS } from "../../lib/labels";
import type { OrganizationCategory } from "../../types";
import { Alert } from "../common/Alert";
import { Button } from "../common/Button";
import { EmptyState } from "../common/EmptyState";
import { SearchInput } from "../common/Input";
import { Skeleton } from "../common/Skeleton";
import { HappeningSoon } from "../events/HappeningSoon";
import { SetupHealthBanner } from "../manage/SetupHealthBanner";
import { ClubRow } from "./ClubRow";
import { CourseRecommendations } from "./CourseRecommendations";

const CATEGORY_IDS = Object.keys(ORGANIZATION_CATEGORY_LABELS) as OrganizationCategory[];

const SKELETON_SLOTS = ["sk-1", "sk-2", "sk-3", "sk-4", "sk-5", "sk-6"];

/**
 * Club directory: a "Clubs" title, a search field, a category select and a single-column list.
 * Search is debounced by 300 ms. The list shows each club's status and, where the student can
 * join, one "Join club" action.
 *
 * @returns The directory page body, including the course recommendations list.
 */
export const ClubDirectory: React.FC = () => {
  const { user } = useAuth();
  const [search, setSearch] = useState("");
  const debouncedSearch = useDebouncedValue(search, 300);
  const [selectedCategory, setSelectedCategory] = useState<"all" | OrganizationCategory>("all");
  const categoryId = useId();

  const contextId = useCourseContext() ?? undefined;

  const { data, isLoading, isError, refetch, fetchNextPage, hasNextPage, isFetchingNextPage } =
    useOrganizations({
      q: debouncedSearch.trim() || undefined,
      category: selectedCategory === "all" ? undefined : selectedCategory,
      context: contextId,
    });

  const organizations = data?.pages.flatMap((page) => page.results) ?? [];

  return (
    <div className="space-y-6">
      {user?.is_staff && <SetupHealthBanner userId={user.id} />}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-title text-text">Clubs</h1>
        {user?.can_start_club && (
          <Link
            to="/club-applications/new"
            className="inline-flex min-h-11 items-center rounded-control border border-border px-4 text-small font-semibold text-text hover:bg-surface-subtle"
          >
            Start a club
          </Link>
        )}
      </div>

      {!contextId && !search.trim() && selectedCategory === "all" && <HappeningSoon />}

      <div className="flex flex-col gap-3 sm:flex-row sm:items-end">
        <search className="block w-full sm:max-w-sm">
          <SearchInput
            type="text"
            aria-label="Search clubs"
            placeholder="Search clubs"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            onClear={() => setSearch("")}
          />
        </search>

        <div className="flex items-center gap-2">
          <label htmlFor={categoryId} className="shrink-0 text-small font-semibold text-text">
            Category
          </label>
          <select
            id={categoryId}
            value={selectedCategory}
            onChange={(e) => setSelectedCategory(e.target.value as "all" | OrganizationCategory)}
            className="min-h-(--control-height) pointer-coarse:min-h-(--control-height-touch) w-full rounded-control border border-control bg-surface px-3 text-body text-text sm:w-auto"
          >
            <option value="all">All categories</option>
            {CATEGORY_IDS.map((id) => (
              <option key={id} value={id}>
                {ORGANIZATION_CATEGORY_LABELS[id]}
              </option>
            ))}
          </select>
        </div>
      </div>

      {isError ? (
        <Alert
          variant="danger"
          action={
            <Button variant="outline" size="sm" onClick={() => refetch()}>
              Retry
            </Button>
          }
        >
          Clubs could not be loaded. Check your connection and try again.
        </Alert>
      ) : isLoading ? (
        <div role="status" aria-busy="true" className="space-y-1">
          <span className="sr-only">Loading clubs</span>
          {SKELETON_SLOTS.map((slotKey) => (
            <div key={slotKey} className="flex min-h-(--row-height) items-center gap-3 py-3">
              <div className="flex-1 space-y-2">
                <Skeleton className="h-5 w-1/2" />
                <Skeleton className="h-4 w-1/3" />
              </div>
              <Skeleton className="h-11 w-24" />
            </div>
          ))}
        </div>
      ) : organizations.length > 0 ? (
        <>
          <ul aria-label="Clubs" className="border-t border-border">
            {organizations.map((org) => (
              <ClubRow key={org.id} organization={org} />
            ))}
          </ul>

          {hasNextPage && (
            <div className="flex justify-center pt-2">
              <Button
                variant="outline"
                onClick={() => fetchNextPage()}
                isLoading={isFetchingNextPage}
              >
                Load more clubs
              </Button>
            </div>
          )}
        </>
      ) : search.trim() || selectedCategory !== "all" ? (
        <EmptyState
          title="No clubs match"
          description="Try a different search or choose another category."
          action={
            <Button
              variant="outline"
              onClick={() => {
                setSearch("");
                setSelectedCategory("all");
              }}
            >
              Clear search and filter
            </Button>
          }
        />
      ) : contextId ? (
        <EmptyState
          title="No clubs are linked to this course yet."
          description="You can still find clubs across campus."
          action={
            <Link
              to="/"
              className="inline-flex min-h-(--control-height) pointer-coarse:min-h-(--control-height-touch) items-center rounded-control border border-control bg-surface px-4 text-body font-semibold text-text transition-colors hover:bg-surface-subtle"
            >
              Browse all clubs
            </Link>
          }
        />
      ) : (
        <EmptyState
          title="No clubs yet"
          description="Clubs appear here once they are created. Check back soon."
        />
      )}

      <CourseRecommendations />
    </div>
  );
};
