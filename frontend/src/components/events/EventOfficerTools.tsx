/**
 * Officer tools for one event, behind a collapsed disclosure so they never sit above the
 * student's primary action: check-in code with Copy and Rotate, publish, cancel and the roster.
 */

import {
  Ban,
  Check,
  ChevronDown,
  Copy,
  Pencil,
  Presentation,
  Radio,
  RotateCw,
  ScanLine,
  Undo2,
  Users,
} from "lucide-react";
import type React from "react";
import { useId, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useCourseContext } from "../../context/CourseContext";
import { useCopyFeedback } from "../../hooks/useCopyFeedback";
import {
  useCancelEvent,
  useCancelEventSeries,
  usePublishEvent,
  usePublishEventSeries,
  useRotatePin,
  useUpdateEvent,
  useWithdrawEvent,
} from "../../hooks/useEvents";
import { useUploadMedia } from "../../hooks/useMedia";
import { useNow } from "../../hooks/useNow";
import { apiFormErrors } from "../../lib/api";
import { canOfferEventEdit } from "../../lib/eventForm";
import { hasEventStarted } from "../../lib/eventList";
import { draftPublishAction, reviewNotice } from "../../lib/eventReview";
import { ACCEPTED_IMAGE_TYPES, imageFileProblem, mediaUploadForm } from "../../lib/media";
import { cn } from "../../lib/utils";
import type { CampusEvent, EventSeriesScope } from "../../types";
import { Alert } from "../common/Alert";
import { Button } from "../common/Button";
import { Modal } from "../common/Modal";
import { CoHostEditor } from "./CoHostEditor";
import { OfficerRosterModal } from "./OfficerRosterModal";
import { PassScannerSheet } from "./PassScannerSheet";

/** Props for {@link EventOfficerTools}. */
export interface EventOfficerToolsProps {
  event: CampusEvent;
}

/** The three cancel scopes for a repeating event, with the line that explains each. */
const SERIES_CANCEL_OPTIONS: { value: EventSeriesScope; label: string; hint: string }[] = [
  { value: "this", label: "This event", hint: "Only this date." },
  {
    value: "following",
    label: "This and following events",
    hint: "This date and every date after it.",
  },
  { value: "all", label: "All events", hint: "Every upcoming date in the series." },
];

/** The confirm button for each cancel scope, so the primary action says what it will do. */
const SERIES_CANCEL_ACTION: Record<EventSeriesScope, string> = {
  this: "Cancel this event",
  following: "Cancel this and following events",
  all: "Cancel all events",
};

/**
 * The "Officer tools" section. It starts open for a draft, because publishing is the next step
 * for the officer, and collapsed otherwise. Render it only for officers and staff.
 *
 * @param props - The event being managed.
 * @returns The disclosure with its dialogs.
 */
export const EventOfficerTools: React.FC<EventOfficerToolsProps> = ({ event }) => {
  const panelId = useId();
  const now = useNow();
  const [isOpen, setIsOpen] = useState(
    event.status === "draft" || event.status === "pending_review",
  );
  const notice = reviewNotice(event);
  const draftPublish = draftPublishAction(event);
  // Cancelling and changing co-hosts belong to the hosting club. A co-host's officers may not.
  const isHostManager = event.is_host_manager === true;
  // Officers of the hosting club may edit any live or draft event. A co-host's officers may edit
  // a single event, but not a date of a repeating one (see canOfferEventEdit).
  const canEdit = canOfferEventEdit(event);
  const { copied: copiedPin, copyFailed, copy } = useCopyFeedback();
  const [isRosterOpen, setIsRosterOpen] = useState(false);
  const [isCancelOpen, setIsCancelOpen] = useState(false);
  const [isScannerOpen, setIsScannerOpen] = useState(false);
  const [cancelScope, setCancelScope] = useState<EventSeriesScope>("this");
  const navigate = useNavigate();
  const contextId = useCourseContext();

  const rotatePinMutation = useRotatePin();
  const uploadMutation = useUploadMedia();
  const updateMutation = useUpdateEvent();
  const pictureInputId = useId();
  const [pictureError, setPictureError] = useState<string | null>(null);
  const publishMutation = usePublishEvent();
  const publishSeriesMutation = usePublishEventSeries();
  const cancelMutation = useCancelEvent();
  const cancelSeriesMutation = useCancelEventSeries();
  const withdrawMutation = useWithdrawEvent();

  // The repeating series this date belongs to, if any. Series dates publish and cancel as a set.
  const seriesId = event.series?.id ?? null;
  // "This and following" cannot reach a date that has started, so it is not offered from then on.
  const scopeOptions = SERIES_CANCEL_OPTIONS.filter(
    (option) => option.value !== "following" || !hasEventStarted(event.starts_at, now),
  );

  const handleCopyPin = async () => {
    if (!event.checkin_pin) return;
    await copy(event.checkin_pin);
  };

  // The picture belongs to the hosting club, so only its officers change it, and not after a cancel.
  const canChangePicture = isHostManager && event.status !== "cancelled";
  const isChangingPicture = uploadMutation.isPending || updateMutation.isPending;
  // A date of a series changes only its own picture, so its actions say so.
  const pictureScope = seriesId ? " for this date" : "";

  /**
   * Uploads a new picture for the event and attaches it. Nothing changes when the upload fails.
   *
   * @param file - The picture the officer chose.
   */
  const changePicture = async (file: File) => {
    setPictureError(null);
    const problem = imageFileProblem(file);
    if (problem) {
      setPictureError(problem);
      return;
    }
    try {
      const asset = await uploadMutation.mutateAsync(
        mediaUploadForm({
          organization: event.organization.id,
          kind: "event_cover",
          file,
          altText: "",
        }),
      );
      await updateMutation.mutateAsync({ id: event.id, data: { cover_id: asset.id } });
    } catch (error) {
      const { fields, formError } = apiFormErrors(error, ["file", "kind", "cover_id"]);
      setPictureError(
        fields.file ??
          fields.kind ??
          fields.cover_id ??
          formError ??
          "That image could not be saved. Try again.",
      );
    }
  };

  /** Detaches the event's picture. The picture stays on the club's account for 30 days. */
  const removePicture = async () => {
    setPictureError(null);
    try {
      await updateMutation.mutateAsync({ id: event.id, data: { cover_id: null } });
    } catch (error) {
      const { formError } = apiFormErrors(error, ["cover_id"]);
      setPictureError(formError ?? "The image could not be removed. Try again.");
    }
  };

  const closeCancel = () => {
    cancelMutation.reset();
    cancelSeriesMutation.reset();
    setCancelScope("this");
    setIsCancelOpen(false);
  };

  const confirmCancel = () => {
    if (seriesId) {
      cancelSeriesMutation.mutate(
        {
          seriesId,
          scope: cancelScope,
          occurrenceId: cancelScope === "all" ? undefined : event.id,
        },
        { onSuccess: closeCancel },
      );
      return;
    }
    cancelMutation.mutate(event.id, { onSuccess: closeCancel });
  };

  return (
    <section aria-label="Officer tools" className="rounded-card border border-border">
      <button
        type="button"
        aria-expanded={isOpen}
        aria-controls={panelId}
        onClick={() => setIsOpen((open) => !open)}
        className="flex min-h-11 w-full cursor-pointer items-center justify-between gap-2 px-4 text-left text-subheading text-text"
      >
        <span>Officer tools</span>
        <ChevronDown
          className={cn("size-5 text-muted transition-transform", isOpen && "rotate-180")}
          aria-hidden="true"
        />
      </button>

      {isOpen && (
        <div
          id={panelId}
          data-density="compact"
          className="space-y-4 border-t border-border px-4 py-4"
        >
          {(canEdit || isHostManager) && (
            <div className="flex flex-wrap gap-3">
              {canEdit && (
                <Button
                  variant="outline"
                  onClick={() => navigate(`/manage/events/${event.id}/edit`)}
                >
                  <Pencil className="size-4" aria-hidden="true" />
                  <span>Edit event</span>
                </Button>
              )}
              {isHostManager && (
                // A copy is made for the hosting club, so a co-host's officers do not see it.
                <Button
                  variant="tertiary"
                  onClick={() => navigate(`/manage/events/new?copy=${event.id}`)}
                >
                  <Copy className="size-4" aria-hidden="true" />
                  <span>Duplicate</span>
                </Button>
              )}
            </div>
          )}
          {notice && (
            <Alert variant={notice.variant} title={notice.title}>
              {notice.body}
            </Alert>
          )}
          {canChangePicture && (
            <div className="space-y-2">
              <p className="text-small text-muted" aria-live="polite">
                {isChangingPicture
                  ? "Saving the image…"
                  : event.cover_url
                    ? "Shown on the event page and in event lists."
                    : "No image yet. Add one to show it on the event page and in lists."}
              </p>
              <div className="flex flex-wrap items-end gap-3">
                <div className="min-w-0 flex-1 basis-56 space-y-1">
                  <label
                    htmlFor={pictureInputId}
                    className="block text-small font-medium text-text"
                  >
                    {`${event.cover_url ? "Change" : "Add"} image${pictureScope}`}
                  </label>
                  <input
                    id={pictureInputId}
                    type="file"
                    accept={ACCEPTED_IMAGE_TYPES.join(",")}
                    disabled={isChangingPicture}
                    aria-describedby={pictureError ? `${pictureInputId}-error` : undefined}
                    className="block min-h-11 w-full text-small text-text file:mr-3 file:min-h-11 file:rounded-control file:border file:border-border file:bg-surface file:px-3 file:py-2 file:text-body"
                    onChange={(change) => {
                      const file = change.target.files?.[0];
                      change.target.value = "";
                      if (file) void changePicture(file);
                    }}
                  />
                </div>
                {event.cover_url && (
                  <Button
                    size="sm"
                    variant="outline"
                    className="min-h-11"
                    disabled={isChangingPicture}
                    isLoading={updateMutation.isPending && !uploadMutation.isPending}
                    onClick={() => void removePicture()}
                  >
                    {`Remove image${pictureScope}`}
                  </Button>
                )}
              </div>
              {pictureError && (
                <p
                  id={`${pictureInputId}-error`}
                  role="alert"
                  className="text-small text-danger-text"
                >
                  {pictureError}
                </p>
              )}
            </div>
          )}
          <div>
            <p className="text-small text-muted">Check-in code</p>
            <div className="mt-1 flex flex-wrap items-center justify-between gap-2">
              <p className="font-mono text-heading tracking-widest text-text">
                {event.checkin_pin || "----"}
              </p>
              <div className="flex items-center gap-1">
                {event.checkin_pin && (
                  <Button size="sm" variant="outline" onClick={() => void handleCopyPin()}>
                    {copiedPin ? (
                      <Check className="size-4" aria-hidden="true" />
                    ) : (
                      <Copy className="size-4" aria-hidden="true" />
                    )}
                    <span>{copiedPin ? "Copied" : "Copy"}</span>
                    <span className="sr-only"> PIN code</span>
                  </Button>
                )}
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => rotatePinMutation.mutate(event.id)}
                  isLoading={rotatePinMutation.isPending}
                  aria-label={event.checkin_pin ? "Rotate PIN code" : "Generate PIN code"}
                >
                  <RotateCw className="size-4" aria-hidden="true" />
                  <span>{event.checkin_pin ? "Rotate PIN" : "Generate PIN"}</span>
                </Button>
              </div>
            </div>
            {copyFailed && (
              <p role="alert" className="mt-1 text-small text-danger-text">
                Could not copy to clipboard.
              </p>
            )}
            {rotatePinMutation.isError && (
              <p role="alert" className="mt-1 text-small text-danger-text">
                {rotatePinMutation.error.message}
              </p>
            )}
          </div>

          <div className="flex flex-wrap gap-2">
            {draftPublish === "all-dates" && seriesId && (
              <Button
                variant="primary"
                isLoading={publishSeriesMutation.isPending}
                onClick={() => publishSeriesMutation.mutate(seriesId)}
              >
                <Radio className="size-4" aria-hidden="true" />
                <span>Publish all dates</span>
              </Button>
            )}
            {draftPublish === "this-date" && (
              <Button
                variant="primary"
                isLoading={publishMutation.isPending}
                onClick={() => publishMutation.mutate(event.id)}
              >
                <Radio className="size-4" aria-hidden="true" />
                <span>Publish Event</span>
              </Button>
            )}
            {event.status === "published" && (
              <>
                <Button
                  variant="outline"
                  onClick={() =>
                    navigate(
                      `${contextId ? `/c/${contextId}` : ""}/events/${event.id}/check-in/present`,
                    )
                  }
                >
                  <Presentation className="size-4" aria-hidden="true" />
                  <span>Present check-in</span>
                </Button>
                <Button variant="outline" onClick={() => setIsScannerOpen(true)}>
                  <ScanLine className="size-4" aria-hidden="true" />
                  <span>Scan passes</span>
                </Button>
              </>
            )}
            {event.status === "pending_review" && (
              <Button
                variant="outline"
                isLoading={withdrawMutation.isPending}
                onClick={() => withdrawMutation.mutate(event.id)}
              >
                <Undo2 className="size-4" aria-hidden="true" />
                <span>Withdraw from review</span>
              </Button>
            )}
            <Button variant="outline" onClick={() => setIsRosterOpen(true)}>
              <Users className="size-4" aria-hidden="true" />
              <span>View Full Roster</span>
            </Button>
            {event.status === "published" && isHostManager && (
              <Button variant="tertiary" onClick={() => setIsCancelOpen(true)}>
                <Ban className="size-4" aria-hidden="true" />
                <span>Cancel event</span>
              </Button>
            )}
          </div>
          <CoHostEditor event={event} canEdit={isHostManager && event.status !== "cancelled"} />
          {publishMutation.isError && (
            <Alert variant="danger">{publishMutation.error.message}</Alert>
          )}
          {publishSeriesMutation.isError && (
            <Alert variant="danger">{publishSeriesMutation.error.message}</Alert>
          )}
          {withdrawMutation.isError && (
            <Alert variant="danger">{withdrawMutation.error.message}</Alert>
          )}
        </div>
      )}

      <OfficerRosterModal
        event={event}
        isOpen={isRosterOpen}
        onClose={() => setIsRosterOpen(false)}
      />

      <PassScannerSheet
        event={event}
        isOpen={isScannerOpen}
        onClose={() => setIsScannerOpen(false)}
      />

      <Modal
        isOpen={isCancelOpen}
        onClose={closeCancel}
        title="Cancel event"
        subtitle={event.title}
        maxWidth="sm"
      >
        <div className="space-y-4">
          {cancelMutation.isError && <Alert variant="danger">{cancelMutation.error.message}</Alert>}
          {cancelSeriesMutation.isError && (
            <Alert variant="danger">{cancelSeriesMutation.error.message}</Alert>
          )}
          {event.series ? (
            <fieldset className="min-w-0 space-y-2 border-0 p-0">
              <legend className="mb-2 text-body text-text">
                Which events does this cancel? Everyone who registered will see them marked as
                cancelled.
              </legend>
              {scopeOptions.map((option) => (
                <label
                  key={option.value}
                  className="flex min-h-11 cursor-pointer items-start gap-3 rounded-control px-1 py-2"
                >
                  <input
                    type="radio"
                    name="cancel-scope"
                    value={option.value}
                    checked={cancelScope === option.value}
                    onChange={() => setCancelScope(option.value)}
                    className="mt-1 size-4 shrink-0 accent-primary"
                  />
                  <span className="min-w-0 space-y-0.5">
                    <span className="block text-body text-text">{option.label}</span>
                    <span className="block text-small text-muted">{option.hint}</span>
                  </span>
                </label>
              ))}
            </fieldset>
          ) : (
            <p className="text-body text-text">
              Everyone who registered will see <strong>{event.title}</strong> marked as cancelled.
            </p>
          )}
          <div className="flex items-center justify-end gap-2 border-t border-border pt-4">
            <Button variant="outline" onClick={closeCancel}>
              Keep event
            </Button>
            <Button
              variant="danger"
              isLoading={cancelMutation.isPending || cancelSeriesMutation.isPending}
              onClick={confirmCancel}
            >
              {event.series ? SERIES_CANCEL_ACTION[cancelScope] : "Cancel this event"}
            </Button>
          </div>
        </div>
      </Modal>
    </section>
  );
};
