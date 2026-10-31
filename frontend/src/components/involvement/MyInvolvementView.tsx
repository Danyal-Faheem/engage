import { CheckCircle2, Clock, Compass, MapPin, ShieldCheck } from "lucide-react";
import { motion } from "motion/react";
import type React from "react";
import { useAuth } from "../../hooks/useAuth";
import { useInvolvement } from "../../hooks/useInvolvement";
import { cardHover, staggerContainer, staggerItem } from "../../lib/motion";
import { Badge } from "../common/Badge";
import { EmptyState } from "../common/EmptyState";
import { Skeleton } from "../common/Skeleton";

/**
 * Geometric academic crest emblem for the Student Involvement Pass.
 */
const PassEmblem: React.FC<{ className?: string }> = ({ className = "w-4 h-4" }) => (
  <svg
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    strokeWidth="1.8"
    strokeLinecap="round"
    strokeLinejoin="round"
    className={className}
    aria-hidden="true"
  >
    <path d="M12 2L4 5v6.5c0 5 3.5 9.5 8 10.5 4.5-1 8-5.5 8-10.5V5l-8-3z" />
    <path d="M12 7v6" />
    <path d="M9 10h6" />
  </svg>
);

/**
 * Student personal involvement portfolio view featuring:
 * 1. Student Involvement Pass (Apple Wallet / ID card aesthetic)
 * 2. Active Memberships (compact list with officer badges)
 * 3. Verified Attendance Ledger (chronological event attendance records)
 */
export const MyInvolvementView: React.FC = () => {
  const { user } = useAuth();
  const { data: involvement, isLoading } = useInvolvement();

  const memberships = involvement?.memberships ?? [];
  const registrations = involvement?.registrations ?? [];
  const attendances = involvement?.attendances ?? [];

  const displayName = user?.display_name || "Campus Community";
  const displayEmail = user?.email || "";

  return (
    <div className="space-y-8">
      {/* View Title */}
      <div>
        <h1 className="text-2xl sm:text-3xl font-extrabold text-stone-900 dark:text-stone-50 tracking-tight">
          My Campus Involvement
        </h1>
        <p className="text-sm text-stone-500 dark:text-stone-400 mt-1">
          Your official record of student organization memberships and verified event attendances.
        </p>
      </div>

      {/* 1. Student Involvement Pass (Apple Wallet / ID Style) */}
      <section aria-label="Student Involvement Pass">
        <div className="rounded-3xl p-6 sm:p-8 bg-stone-900 text-stone-50 border border-stone-800 shadow-xl overflow-hidden relative transition-all">
          {/* Ambient subtle glow background */}
          <div className="absolute -right-16 -top-16 w-64 h-64 rounded-full bg-stone-800/40 blur-3xl pointer-events-none" />

          {/* Header row: Campus Emblem & Pass Type */}
          <div className="flex items-center justify-between pb-6 border-b border-white/10">
            <div className="flex items-center gap-2 text-stone-400">
              <PassEmblem className="w-4 h-4 text-stone-300" />
              <span className="text-[11px] font-semibold uppercase tracking-widest text-stone-300">
                Engage Student Life
              </span>
            </div>
            <span className="text-[10px] font-bold uppercase tracking-widest px-2.5 py-1 rounded-full bg-white/10 text-stone-200 border border-white/15">
              Official Pass
            </span>
          </div>

          {/* Card Body: Student identity */}
          <div className="my-6 space-y-1">
            <h2 className="text-2xl sm:text-3xl font-extrabold tracking-tight text-white">
              {displayName}
            </h2>
            <p className="text-xs sm:text-sm text-stone-300 font-normal">{displayEmail}</p>
            <div className="pt-2">
              <span className="inline-flex items-center px-2.5 py-1 rounded-full text-xs font-semibold bg-white/10 text-stone-200 border border-white/15">
                {user?.is_staff ? "Campus Administrator" : "Student Member"}
              </span>
            </div>
          </div>

          {/* Summary Row: Participation Metrics */}
          <div className="grid grid-cols-3 gap-4 pt-6 border-t border-white/10">
            <div>
              <p className="text-xl sm:text-2xl font-extrabold text-white">{memberships.length}</p>
              <p className="text-xs text-stone-400 font-medium mt-0.5">Enrolled Clubs</p>
            </div>
            <div>
              <p className="text-xl sm:text-2xl font-extrabold text-white">
                {registrations.length}
              </p>
              <p className="text-xs text-stone-400 font-medium mt-0.5">Event RSVPs</p>
            </div>
            <div>
              <p className="text-xl sm:text-2xl font-extrabold text-white">{attendances.length}</p>
              <p className="text-xs text-stone-400 font-medium mt-0.5">Verified Attendances</p>
            </div>
          </div>
        </div>
      </section>

      {/* 2. Active Memberships */}
      <section className="space-y-4">
        <div className="flex items-center justify-between">
          <h2 className="text-lg font-bold text-stone-900 dark:text-stone-100 tracking-tight flex items-center gap-2">
            <Compass className="w-4 h-4 text-stone-400" />
            <span>Active Memberships</span>
          </h2>
          <span className="text-xs text-stone-400 font-medium">
            {memberships.length} {memberships.length === 1 ? "organization" : "organizations"}
          </span>
        </div>

        {isLoading ? (
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <Skeleton className="h-20 w-full rounded-2xl" />
            <Skeleton className="h-20 w-full rounded-2xl" />
          </div>
        ) : memberships.length > 0 ? (
          <motion.div
            variants={staggerContainer}
            initial="hidden"
            animate="visible"
            className="grid grid-cols-1 sm:grid-cols-2 gap-4"
          >
            {memberships.map((membership) => (
              <motion.div
                key={membership.id}
                variants={staggerItem}
                whileHover={cardHover}
                className="rounded-2xl bg-white dark:bg-stone-900 border border-stone-200/90 dark:border-stone-800 p-4 flex items-center justify-between gap-4 transition-colors"
              >
                <div className="flex items-center gap-3.5 min-w-0">
                  <div className="w-12 h-12 rounded-xl overflow-hidden bg-stone-100 dark:bg-stone-800 border border-stone-200/60 dark:border-stone-700/60 flex-shrink-0">
                    <img
                      src={membership.organization.logo_url}
                      alt=""
                      className="w-full h-full object-cover"
                    />
                  </div>
                  <div className="min-w-0">
                    <h3 className="text-sm font-bold text-stone-900 dark:text-stone-100 truncate">
                      {membership.organization.name}
                    </h3>
                    <p className="text-xs text-stone-400 mt-0.5 font-normal">
                      Member since {new Date(membership.created_at).toLocaleDateString()}
                    </p>
                  </div>
                </div>

                <div className="flex-shrink-0">
                  {membership.role === "officer" || membership.role === "admin" ? (
                    <Badge variant="officer" size="sm">
                      {membership.officer_title || "Officer"}
                    </Badge>
                  ) : (
                    <Badge variant="default" size="sm">
                      Member
                    </Badge>
                  )}
                </div>
              </motion.div>
            ))}
          </motion.div>
        ) : (
          <EmptyState
            icon={<Compass className="w-6 h-6 text-stone-400" />}
            title="No club memberships yet"
            description="Explore the Clubs Directory to join student organizations that match your interests."
          />
        )}
      </section>

      {/* 3. Verified Attendance Ledger */}
      <section className="space-y-4">
        <div className="flex items-center justify-between">
          <h2 className="text-lg font-bold text-stone-900 dark:text-stone-100 tracking-tight flex items-center gap-2">
            <ShieldCheck className="w-4 h-4 text-emerald-600 dark:text-emerald-400" />
            <span>Verified Attendance Ledger</span>
          </h2>
          <span className="text-xs text-stone-400 font-medium">
            {attendances.length} {attendances.length === 1 ? "record" : "records"}
          </span>
        </div>

        {isLoading ? (
          <div className="space-y-3">
            <Skeleton className="h-20 w-full rounded-2xl" />
            <Skeleton className="h-20 w-full rounded-2xl" />
          </div>
        ) : attendances.length > 0 ? (
          <div className="space-y-3">
            {attendances.map((att) => (
              <motion.div
                key={att.id}
                whileHover={cardHover}
                className="rounded-2xl bg-white dark:bg-stone-900 border border-stone-200/90 dark:border-stone-800 p-4.5 flex flex-col sm:flex-row sm:items-center justify-between gap-4 transition-colors"
              >
                <div className="flex items-start sm:items-center gap-3.5 min-w-0">
                  <div className="w-10 h-10 rounded-xl bg-emerald-50 dark:bg-emerald-950/60 text-emerald-600 dark:text-emerald-400 flex items-center justify-center flex-shrink-0 border border-emerald-200/50 dark:border-emerald-800/50">
                    <CheckCircle2 className="w-5 h-5" />
                  </div>
                  <div className="min-w-0">
                    <h3 className="text-sm font-bold text-stone-900 dark:text-stone-100 truncate">
                      {att.registration.event.title}
                    </h3>
                    <div className="flex items-center gap-3 text-xs text-stone-500 dark:text-stone-400 mt-1 flex-wrap">
                      <span className="flex items-center gap-1">
                        <MapPin className="w-3.5 h-3.5 text-stone-400 flex-shrink-0" />
                        <span className="truncate">{att.registration.event.location}</span>
                      </span>
                      <span className="flex items-center gap-1 font-normal">
                        <Clock className="w-3.5 h-3.5 text-stone-400 flex-shrink-0" />
                        <span>Checked in {new Date(att.checked_in_at).toLocaleDateString()}</span>
                      </span>
                      {att.registration.event.organization?.name && (
                        <span className="text-stone-400">
                          · {att.registration.event.organization.name}
                        </span>
                      )}
                    </div>
                  </div>
                </div>

                <div className="flex items-center gap-2.5 self-start sm:self-auto flex-shrink-0">
                  <span className="inline-flex items-center gap-1 text-xs font-semibold text-emerald-700 dark:text-emerald-300 bg-emerald-50 dark:bg-emerald-950/60 px-2.5 py-1 rounded-full border border-emerald-200/60 dark:border-emerald-800/60">
                    <CheckCircle2 className="w-3.5 h-3.5 text-emerald-600 dark:text-emerald-400" />
                    <span>Verified via PIN</span>
                  </span>
                  {att.checked_in_by && (
                    <span className="text-[11px] text-stone-400 hidden md:inline font-normal">
                      by {att.checked_in_by.display_name}
                    </span>
                  )}
                </div>
              </motion.div>
            ))}
          </div>
        ) : (
          <EmptyState
            icon={<ShieldCheck className="w-6 h-6 text-stone-400" />}
            title="No verified attendances yet"
            description="Attend campus events and check in with the 4-digit PIN to record your verified attendance here."
          />
        )}
      </section>
    </div>
  );
};
