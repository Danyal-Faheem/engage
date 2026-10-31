/**
 * Club Directory catalog view with infinite pagination and real-time search.
 */

import { Compass } from "lucide-react";
import { motion } from "motion/react";
import type React from "react";
import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { useCourseContext } from "../../context/CourseContext";
import { useOrganizations } from "../../hooks/useOrganizations";
import { microTapScale, staggerContainer, staggerItem } from "../../lib/motion";
import { cn } from "../../lib/utils";
import type { Organization } from "../../types";
import { Button } from "../common/Button";
import { EmptyState } from "../common/EmptyState";
import { SearchInput } from "../common/Input";
import { Skeleton } from "../common/Skeleton";
import { ClubCard } from "./ClubCard";
import { ClubEditModal } from "./ClubEditModal";

const CATEGORIES: { id: string; label: string }[] = [
  { id: "all", label: "All Clubs" },
  { id: "tech", label: "Technology" },
  { id: "academic", label: "Academic" },
  { id: "arts", label: "Arts & Culture" },
  { id: "sports", label: "Sports & Rec" },
];

const SKELETON_SLOTS = ["sk-1", "sk-2", "sk-3", "sk-4", "sk-5", "sk-6"];

/**
 * Club Directory view featuring instant real-time search, category pill filter chips,
 * Apple fluid grid layouts, and profile modal orchestration.
 */
export const ClubDirectory: React.FC = () => {
  const [search, setSearch] = useState("");
  const [selectedCategory, setSelectedCategory] = useState("all");
  const [editingOrg, setEditingOrg] = useState<Organization | null>(null);

  const contextId = useCourseContext() ?? undefined;
  const navigate = useNavigate();

  const { data, isLoading, fetchNextPage, hasNextPage, isFetchingNextPage } = useOrganizations({
    search: search.trim() || undefined,
    category: selectedCategory === "all" ? undefined : selectedCategory,
    context: contextId,
  });

  const organizations = data?.pages.flatMap((page) => page.results) ?? [];

  const handleOpenDetails = (org: Organization) => {
    const path = contextId ? `/c/${contextId}/clubs/${org.slug}` : `/clubs/${org.slug}`;
    navigate(path);
  };

  return (
    <div className="space-y-6">
      {/* Hero Header */}
      <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl sm:text-3xl font-extrabold text-stone-900 dark:text-stone-50 tracking-tight">
            Discover Campus Clubs
          </h1>
          <p className="text-sm text-stone-500 dark:text-stone-400 mt-1">
            Explore active student organizations, engineering teams, and campus guilds.
          </p>
        </div>
      </div>

      {/* Search and Category Filter Bar */}
      <div className="flex flex-col sm:flex-row items-stretch sm:items-center justify-between gap-3">
        <div className="w-full sm:max-w-xs">
          <SearchInput
            placeholder="Search clubs, tags, or topics..."
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            onClear={() => setSearch("")}
          />
        </div>

        {/* Category Pill Filters */}
        <div className="flex items-center gap-1.5 overflow-x-auto pb-1 sm:pb-0 scrollbar-none">
          {CATEGORIES.map((cat) => {
            const isSelected = selectedCategory === cat.id;
            return (
              <motion.button
                key={cat.id}
                type="button"
                whileTap={microTapScale}
                onClick={() => setSelectedCategory(cat.id)}
                className={cn(
                  "px-3 py-1.5 rounded-full text-xs font-semibold whitespace-nowrap cursor-pointer transition-colors border",
                  isSelected
                    ? "bg-stone-900 text-stone-50 border-stone-900 dark:bg-stone-100 dark:text-stone-900 dark:border-stone-100 shadow-xs"
                    : "bg-white dark:bg-stone-900 text-stone-600 dark:text-stone-300 border-stone-200 dark:border-stone-800 hover:bg-stone-50 dark:hover:bg-stone-800",
                )}
              >
                {cat.label}
              </motion.button>
            );
          })}
        </div>
      </div>

      {/* Directory Grid */}
      {isLoading ? (
        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-5">
          {SKELETON_SLOTS.map((slotKey) => (
            <div
              key={slotKey}
              className="rounded-2xl bg-white dark:bg-stone-900 border border-stone-200/80 dark:border-stone-800 p-5 space-y-4"
            >
              <div className="flex items-start justify-between">
                <Skeleton className="w-14 h-14 rounded-2xl" />
                <Skeleton className="w-16 h-5 rounded-full" />
              </div>
              <Skeleton className="w-3/4 h-5 rounded-md" />
              <Skeleton className="w-full h-10 rounded-md" />
              <div className="pt-4 border-t border-stone-100 dark:border-stone-800 flex justify-between">
                <Skeleton className="w-20 h-4 rounded-md" />
                <Skeleton className="w-16 h-7 rounded-lg" />
              </div>
            </div>
          ))}
        </div>
      ) : organizations.length > 0 ? (
        <>
          <motion.div
            variants={staggerContainer}
            initial="hidden"
            animate="visible"
            className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-5"
          >
            {organizations.map((org) => (
              <motion.div key={org.id} variants={staggerItem}>
                <ClubCard organization={org} onOpenDetails={handleOpenDetails} />
              </motion.div>
            ))}
          </motion.div>

          {hasNextPage && (
            <div className="flex justify-center pt-4">
              <Button
                variant="outline"
                onClick={() => fetchNextPage()}
                isLoading={isFetchingNextPage}
                className="text-xs"
              >
                Load more clubs
              </Button>
            </div>
          )}
        </>
      ) : (
        <EmptyState
          icon={<Compass className="w-6 h-6 text-stone-400" />}
          title="No clubs found"
          description={
            search
              ? `No student organizations matched "${search}". Try adjusting your search query.`
              : "No clubs available in this category yet."
          }
        />
      )}

      {/* Officer Editing Modal */}
      <ClubEditModal
        organization={editingOrg}
        isOpen={Boolean(editingOrg)}
        onClose={() => setEditingOrg(null)}
      />
    </div>
  );
};
