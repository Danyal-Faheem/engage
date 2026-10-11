import {
  Award,
  CalendarCheck,
  CheckCircle2,
  Clock,
  Compass,
  MapPin,
  ShieldCheck,
  UserCheck,
  Users,
} from "lucide-react";
import { motion } from "motion/react";
import type React from "react";
import { useInvolvement } from "../../hooks/useInvolvement";
import { cardHover, staggerContainer, staggerItem } from "../../lib/motion";
import { Badge } from "../common/Badge";
import { EmptyState } from "../common/EmptyState";
import { Skeleton } from "../common/Skeleton";

/**
 * Student personal involvement portfolio view displaying enrolled clubs,
 * upcoming event RSVPs, and verified attendance activity timeline.
 */
export const MyInvolvementView: React.FC = () => {
  const { data: involvement, isLoading } = useInvolvement();

  const memberships = involvement?.memberships ?? [];
  const registrations = involvement?.registrations ?? [];
  const attendances = involvement?.attendances ?? [];

  return (
    <div className="space-y-8">
      {/* Header */}
      <div>
        <h1 className="text-2xl sm:text-3xl font-extrabold text-stone-900 dark:text-stone-50 tracking-tight">
          My Campus Involvement
        </h1>
        <p className="text-sm text-stone-500 dark:text-stone-400 mt-1">
          Your personal record of student organization memberships and verified event attendances.
        </p>
      </div>

      {/* Metrics Row */}
      <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
        <div className="rounded-2xl bg-white dark:bg-stone-900 border border-stone-200/80 dark:border-stone-800 p-5 shadow-xs flex items-center gap-4">
          <div className="w-12 h-12 rounded-xl bg-blue-50 dark:bg-blue-950/60 text-blue-600 dark:text-blue-400 flex items-center justify-center">
            <Users className="w-6 h-6" />
          </div>
          <div>
            <span className="text-2xl font-black text-stone-900 dark:text-stone-100">
              {memberships.length}
            </span>
            <p className="text-xs font-semibold text-stone-500 dark:text-stone-400">
              Enrolled Clubs
            </p>
          </div>
        </div>

        <div className="rounded-2xl bg-white dark:bg-stone-900 border border-stone-200/80 dark:border-stone-800 p-5 shadow-xs flex items-center gap-4">
          <div className="w-12 h-12 rounded-xl bg-amber-50 dark:bg-amber-950/60 text-amber-600 dark:text-amber-400 flex items-center justify-center">
            <CalendarCheck className="w-6 h-6" />
          </div>
          <div>
            <span className="text-2xl font-black text-stone-900 dark:text-stone-100">
              {registrations.length}
            </span>
            <p className="text-xs font-semibold text-stone-500 dark:text-stone-400">Event RSVPs</p>
          </div>
        </div>

        <div className="rounded-2xl bg-white dark:bg-stone-900 border border-stone-200/80 dark:border-stone-800 p-5 shadow-xs flex items-center gap-4">
          <div className="w-12 h-12 rounded-xl bg-emerald-50 dark:bg-emerald-950/60 text-emerald-600 dark:text-emerald-400 flex items-center justify-center">
            <Award className="w-6 h-6" />
          </div>
          <div>
            <span className="text-2xl font-black text-stone-900 dark:text-stone-100">
              {attendances.length}
            </span>
            <p className="text-xs font-semibold text-stone-500 dark:text-stone-400">
              Verified Attendances
            </p>
          </div>
        </div>
      </div>

      {/* Enrolled Clubs Section */}
      <section className="space-y-4">
        <h2 className="text-lg font-bold text-stone-900 dark:text-stone-100 tracking-tight flex items-center gap-2">
          <Compass className="w-4 h-4 text-stone-400" />
          <span>Active Club Memberships</span>
        </h2>

        {isLoading ? (
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <Skeleton className="h-24 w-full" />
            <Skeleton className="h-24 w-full" />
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
                className="rounded-2xl bg-white dark:bg-stone-900 border border-stone-200/80 dark:border-stone-800 p-4 shadow-xs flex items-center gap-4"
              >
                <div className="w-12 h-12 rounded-xl overflow-hidden bg-stone-100 dark:bg-stone-800 border border-stone-200/60 dark:border-stone-700/60 flex-shrink-0">
                  <img
                    src={membership.organization.logo_url}
                    alt=""
                    className="w-full h-full object-cover"
                  />
                </div>
                <div className="flex-1 min-w-0">
                  <div className="flex items-center gap-2">
                    <h3 className="text-sm font-bold text-stone-900 dark:text-stone-100 truncate">
                      {membership.organization.name}
                    </h3>
                  </div>
                  <p className="text-xs text-stone-400 font-mono mt-0.5">
                    Member since {new Date(membership.created_at).toLocaleDateString()}
                  </p>
                </div>
                <Badge variant={membership.role === "officer" ? "officer" : "default"} size="sm">
                  {membership.officer_title || membership.role}
                </Badge>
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

      {/* Verified Attendance Timeline */}
      <section className="space-y-4">
        <h2 className="text-lg font-bold text-stone-900 dark:text-stone-100 tracking-tight flex items-center gap-2">
          <ShieldCheck className="w-4 h-4 text-emerald-500" />
          <span>Verified Attendance History</span>
        </h2>

        {isLoading ? (
          <div className="space-y-3">
            <Skeleton className="h-20 w-full" />
            <Skeleton className="h-20 w-full" />
          </div>
        ) : attendances.length > 0 ? (
          <div className="space-y-3">
            {attendances.map((att) => (
              <motion.div
                key={att.id}
                whileHover={cardHover}
                className="rounded-2xl bg-white dark:bg-stone-900 border border-stone-200/80 dark:border-stone-800 p-4 shadow-xs flex flex-col sm:flex-row sm:items-center justify-between gap-4"
              >
                <div className="flex items-start sm:items-center gap-3.5">
                  <div className="w-10 h-10 rounded-xl bg-emerald-50 dark:bg-emerald-950/60 text-emerald-600 dark:text-emerald-400 flex items-center justify-center flex-shrink-0">
                    <CheckCircle2 className="w-5 h-5" />
                  </div>
                  <div>
                    <h4 className="text-sm font-bold text-stone-900 dark:text-stone-100">
                      {att.registration.event.title}
                    </h4>
                    <div className="flex items-center gap-3 text-xs text-stone-500 dark:text-stone-400 mt-1 flex-wrap">
                      <span className="flex items-center gap-1">
                        <MapPin className="w-3.5 h-3.5" />
                        {att.registration.event.location}
                      </span>
                      <span className="flex items-center gap-1 font-mono">
                        <Clock className="w-3.5 h-3.5" />
                        Checked in {new Date(att.checked_in_at).toLocaleString()}
                      </span>
                    </div>
                  </div>
                </div>

                <div className="flex items-center gap-2 self-start sm:self-auto">
                  <Badge variant="success" size="sm">
                    <UserCheck className="w-3 h-3" />
                    <span>PIN Verified</span>
                  </Badge>
                  {att.checked_in_by && (
                    <span className="text-[11px] text-stone-400">
                      Verified by {att.checked_in_by.display_name}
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
            description="Attend events and use the 4-digit check-in keypad to record your verified attendance here."
          />
        )}
      </section>
    </div>
  );
};
