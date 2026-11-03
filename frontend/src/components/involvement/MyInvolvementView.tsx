import {
  AlertCircle,
  Calendar,
  Check,
  CheckCircle2,
  Clock,
  Compass,
  Copy,
  ExternalLink,
  MapPin,
  RotateCw,
  ShieldCheck,
} from "lucide-react";
import { motion } from "motion/react";
import type React from "react";
import { useState } from "react";
import { useAuth } from "../../hooks/useAuth";
import { useRotateCalendarToken } from "../../hooks/useCalendarToken";
import { useInvolvement } from "../../hooks/useInvolvement";
import { CHECKIN_PIN_LENGTH } from "../../lib/checkin";
import { cardHover, staggerContainer, staggerItem } from "../../lib/motion";
import { Badge } from "../common/Badge";
import { Button } from "../common/Button";
import { EmptyState } from "../common/EmptyState";
import { OrganizationLogo } from "../common/OrganizationLogo";
import { Skeleton } from "../common/Skeleton";
import { YourCoursesSection } from "./YourCoursesSection";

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
 * 2. Calendar Subscription card with token rotation and iCal feed URL
 * 3. Active Memberships (compact list with officer badges)
 * 4. Verified Attendance Ledger (chronological event attendance records)
 */
export const MyInvolvementView: React.FC = () => {
  const { user } = useAuth();
  const { data: involvement, isLoading, isError, error, refetch } = useInvolvement();

  const [calendarToken, setCalendarToken] = useState<string | null>(null);
  const [copiedCalendar, setCopiedCalendar] = useState(false);
  const rotateCalendarTokenMutation = useRotateCalendarToken();

  const handleGetCalendarToken = () => {
    rotateCalendarTokenMutation.mutate(undefined, {
      onSuccess: (res) => {
        setCalendarToken(res.token);
      },
    });
  };

  const handleCopyCalendarUrl = (url: string) => {
    if (navigator?.clipboard?.writeText) {
      navigator.clipboard
        .writeText(url)
        .then(() => {
          setCopiedCalendar(true);
          setTimeout(() => setCopiedCalendar(false), 2000);
        })
        .catch(() => {});
    }
  };

  if (isError) {
    return (
      <div className="space-y-6">
        <div>
          <h1 className="text-2xl sm:text-3xl font-extrabold text-text tracking-tight">
            My Campus Involvement
          </h1>
          <p className="text-sm text-muted mt-1">
            Your official record of student organization memberships and verified event attendances.
          </p>
        </div>
        <div
          role="alert"
          aria-live="assertive"
          className="rounded-2xl p-6 bg-danger-bg border border-danger/30 text-center space-y-3"
        >
          <div className="flex flex-col items-center gap-2">
            <AlertCircle className="w-8 h-8 text-danger-text" />
            <h2 className="text-sm font-semibold text-danger-text">
              Failed to load your involvement records
            </h2>
            <p className="text-xs text-danger-text max-w-sm">
              {error
                ? (error as Error).message
                : "An unexpected error occurred while retrieving your portfolio."}
            </p>
          </div>
          <Button
            variant="outline"
            size="sm"
            onClick={() => refetch()}
            className="text-xs border-danger/30 text-danger-text hover:bg-danger-bg"
          >
            Retry
          </Button>
        </div>
      </div>
    );
  }

  // Course spaces are memberships too, but they belong in "Your courses", not the club list.
  const allMemberships = involvement?.memberships ?? [];
  const memberships = allMemberships.filter(
    (membership) => membership.organization.kind !== "course_space",
  );
  const courseSpaces = allMemberships.filter(
    (membership) => membership.organization.kind === "course_space",
  );
  const registrations = involvement?.registrations ?? [];
  const attendances = involvement?.attendances ?? [];

  const displayName = user?.display_name || "Campus Community";
  const displayEmail = user?.email || "";

  const calendarPath = calendarToken ? `/api/v1/me/calendar.ics?token=${calendarToken}` : null;
  const webcalUrl =
    calendarPath && typeof window !== "undefined"
      ? `webcal://${window.location.host}${calendarPath}`
      : null;
  const httpsCalendarUrl =
    calendarPath && typeof window !== "undefined"
      ? `${window.location.origin}${calendarPath}`
      : null;

  return (
    <div className="space-y-8">
      {/* View Title */}
      <div>
        <h1 className="text-2xl sm:text-3xl font-extrabold text-text tracking-tight">
          My Campus Involvement
        </h1>
        <p className="text-sm text-muted mt-1">
          Your official record of student organization memberships and verified event attendances.
        </p>
      </div>

      {/* 1. Student Involvement Pass (Apple Wallet / ID Style) */}
      <section aria-label="Student Involvement Pass">
        <div className="rounded-3xl p-6 sm:p-8 bg-primary text-on-primary border border-primary shadow-xl overflow-hidden relative transition-all">
          {/* Ambient subtle glow background */}
          <div className="absolute -right-16 -top-16 w-64 h-64 rounded-full bg-on-primary/10 blur-3xl pointer-events-none" />

          {/* Header row: Campus Emblem & Pass Type */}
          <div className="flex items-center justify-between pb-6 border-b border-on-primary/10">
            <div className="flex items-center gap-2 text-on-primary">
              <PassEmblem className="w-4 h-4 text-on-primary" />
              <span className="text-[11px] font-semibold uppercase tracking-widest text-on-primary">
                Engage Student Life
              </span>
            </div>
            <span className="text-[10px] font-bold uppercase tracking-widest px-2.5 py-1 rounded-full bg-on-primary/10 text-on-primary border border-on-primary/15">
              Official Pass
            </span>
          </div>

          {/* Card Body: Student identity */}
          <div className="my-6 space-y-1">
            <h2 className="text-2xl sm:text-3xl font-extrabold tracking-tight text-on-primary">
              {displayName}
            </h2>
            <p className="text-xs sm:text-sm text-on-primary font-normal">{displayEmail}</p>
            <div className="pt-2">
              <span className="inline-flex items-center px-2.5 py-1 rounded-full text-xs font-semibold bg-on-primary/10 text-on-primary border border-on-primary/15">
                {user?.is_staff ? "Campus Administrator" : "Student Member"}
              </span>
            </div>
          </div>

          {/* Summary Row: Participation Metrics */}
          <div className="grid grid-cols-3 gap-4 pt-6 border-t border-on-primary/10">
            <div>
              <p className="text-xl sm:text-2xl font-extrabold text-on-primary">
                {memberships.length}
              </p>
              <p className="text-xs text-on-primary font-medium mt-0.5">Enrolled Clubs</p>
            </div>
            <div>
              <p className="text-xl sm:text-2xl font-extrabold text-on-primary">
                {registrations.length}
              </p>
              <p className="text-xs text-on-primary font-medium mt-0.5">Event RSVPs</p>
            </div>
            <div>
              <p className="text-xl sm:text-2xl font-extrabold text-on-primary">
                {attendances.length}
              </p>
              <p className="text-xs text-on-primary font-medium mt-0.5">Verified Attendances</p>
            </div>
          </div>
        </div>
      </section>

      {/* 2. Calendar Subscription UI */}
      <section aria-label="Calendar Subscription" className="space-y-4">
        <div className="rounded-3xl bg-surface-raised border border-border p-6 sm:p-7 shadow-sm space-y-4">
          <div className="flex items-start justify-between gap-4 flex-wrap">
            <div className="flex items-center gap-3">
              <div className="w-10 h-10 rounded-2xl bg-warning-bg border border-warning/30 flex items-center justify-center text-warning-text flex-shrink-0">
                <Calendar className="w-5 h-5" />
              </div>
              <div>
                <h2 className="text-base font-bold text-text tracking-tight">
                  Personal Calendar Feed
                </h2>
                <p className="text-xs text-muted mt-0.5">
                  Sync all your RSVP'd campus events automatically into Apple Calendar, Google
                  Calendar, or Outlook.
                </p>
              </div>
            </div>

            {!calendarToken && (
              <Button
                variant="outline"
                size="sm"
                onClick={handleGetCalendarToken}
                isLoading={rotateCalendarTokenMutation.isPending}
                className="text-xs gap-1.5 self-start sm:self-auto"
                aria-label="Subscribe to Calendar feed"
              >
                <Calendar className="w-3.5 h-3.5" />
                <span>Subscribe to Calendar</span>
              </Button>
            )}
          </div>

          {httpsCalendarUrl && webcalUrl && (
            <div className="space-y-3 pt-2 border-t border-border">
              <div className="flex flex-col sm:flex-row items-stretch sm:items-center gap-2">
                <div className="flex-1 font-mono text-xs bg-surface-subtle p-2.5 rounded-xl border border-border text-text truncate select-all">
                  {httpsCalendarUrl}
                </div>
                <div className="flex items-center gap-2 flex-wrap">
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => handleCopyCalendarUrl(httpsCalendarUrl)}
                    className="text-xs gap-1.5 bg-surface-raised flex-1 sm:flex-initial"
                  >
                    {copiedCalendar ? (
                      <>
                        <Check className="w-3.5 h-3.5 text-success-text" />
                        <span>Copied!</span>
                      </>
                    ) : (
                      <>
                        <Copy className="w-3.5 h-3.5" />
                        <span>Copy URL</span>
                      </>
                    )}
                    <span className="sr-only"> for the HTTPS calendar feed</span>
                  </Button>
                  <a
                    href={webcalUrl}
                    className="inline-flex items-center justify-center gap-1.5 px-3 py-1.5 rounded-xl bg-primary text-on-primary text-xs font-semibold hover:opacity-90 transition-opacity flex-1 sm:flex-initial"
                  >
                    <ExternalLink className="w-3.5 h-3.5" />
                    <span>Open Feed</span>
                    <span className="sr-only"> in your calendar app</span>
                  </a>
                  <Button
                    variant="ghost"
                    size="sm"
                    onClick={handleGetCalendarToken}
                    isLoading={rotateCalendarTokenMutation.isPending}
                    className="text-xs gap-1 text-muted hover:text-text"
                    title="Generate new feed token if compromised"
                  >
                    <RotateCw className="w-3.5 h-3.5" />
                    <span>Rotate Token</span>
                    <span className="sr-only"> for the calendar subscription</span>
                  </Button>
                </div>
              </div>
              <p className="text-[11px] text-muted">
                This private feed URL includes a secure access token. Click{" "}
                <strong>Rotate Token</strong> if you ever need to revoke access or generate a fresh
                URL.
              </p>
            </div>
          )}
        </div>
      </section>

      {/* 3. Active Memberships */}
      <section className="space-y-4">
        <div className="flex items-center justify-between">
          <h2 className="text-lg font-bold text-text tracking-tight flex items-center gap-2">
            <Compass className="w-4 h-4 text-muted" />
            <span>Active Memberships</span>
          </h2>
          <span className="text-xs text-muted font-medium">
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
                className="rounded-2xl bg-surface-raised border border-border p-4 flex items-center justify-between gap-4 transition-colors"
              >
                <div className="flex items-center gap-3.5 min-w-0">
                  <div className="w-12 h-12 rounded-xl overflow-hidden bg-surface-subtle border border-border flex-shrink-0">
                    <OrganizationLogo
                      name={membership.organization.name}
                      logoUrl={membership.organization.logo_url}
                      decorative
                      className="w-full h-full"
                      textClassName="text-xs"
                    />
                  </div>
                  <div className="min-w-0">
                    <h3 className="text-sm font-bold text-text truncate">
                      {membership.organization.name}
                    </h3>
                    <p className="text-xs text-muted mt-0.5 font-normal">
                      Member since {new Date(membership.created_at).toLocaleDateString()}
                    </p>
                  </div>
                </div>

                <div className="flex-shrink-0">
                  {membership.role === "officer" ? (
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
            icon={<Compass className="w-6 h-6 text-muted" />}
            title="No club memberships yet"
            description="Explore the Clubs Directory to join student organizations that match your interests."
          />
        )}
      </section>

      {/* 3b. Course spaces, course-signal privacy and the course data disclosure */}
      <YourCoursesSection spaces={courseSpaces} isLoading={isLoading} />

      {/* 4. Verified Attendance Ledger */}
      <section className="space-y-4">
        <div className="flex items-center justify-between">
          <h2 className="text-lg font-bold text-text tracking-tight flex items-center gap-2">
            <ShieldCheck className="w-4 h-4 text-success-text" />
            <span>Verified Attendance Ledger</span>
          </h2>
          <span className="text-xs text-muted font-medium">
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
                className="rounded-2xl bg-surface-raised border border-border p-4.5 flex flex-col sm:flex-row sm:items-center justify-between gap-4 transition-colors"
              >
                <div className="flex items-start sm:items-center gap-3.5 min-w-0">
                  <div className="w-10 h-10 rounded-xl bg-success-bg text-success-text flex items-center justify-center flex-shrink-0 border border-success/30">
                    <CheckCircle2 className="w-5 h-5" />
                  </div>
                  <div className="min-w-0">
                    <h3 className="text-sm font-bold text-text truncate">
                      {att.registration.event.title}
                    </h3>
                    <div className="flex items-center gap-3 text-xs text-muted mt-1 flex-wrap">
                      <span className="flex items-center gap-1">
                        <MapPin className="w-3.5 h-3.5 text-muted flex-shrink-0" />
                        <span className="truncate">{att.registration.event.location}</span>
                      </span>
                      <span className="flex items-center gap-1 font-normal">
                        <Clock className="w-3.5 h-3.5 text-muted flex-shrink-0" />
                        <span>Checked in {new Date(att.checked_in_at).toLocaleDateString()}</span>
                      </span>
                      {att.registration.event.organization?.name && (
                        <span className="text-muted">
                          · {att.registration.event.organization.name}
                        </span>
                      )}
                    </div>
                  </div>
                </div>

                <div className="flex items-center gap-2.5 self-start sm:self-auto flex-shrink-0">
                  <span className="inline-flex items-center gap-1 text-xs font-semibold text-success-text bg-success-bg px-2.5 py-1 rounded-full border border-success/30">
                    <CheckCircle2 className="w-3.5 h-3.5 text-success-text" />
                    <span>Verified via PIN</span>
                  </span>
                  {att.checked_in_by && (
                    <span className="text-[11px] text-muted hidden md:inline font-normal">
                      by {att.checked_in_by.display_name}
                    </span>
                  )}
                </div>
              </motion.div>
            ))}
          </div>
        ) : (
          <EmptyState
            icon={<ShieldCheck className="w-6 h-6 text-muted" />}
            title="No verified attendances yet"
            description={`Attend campus events and check in with the ${CHECKIN_PIN_LENGTH}-digit PIN to record your verified attendance here.`}
          />
        )}
      </section>
    </div>
  );
};
