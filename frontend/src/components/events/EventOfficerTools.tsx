/**
 * Officer tools for one event, behind a collapsed disclosure so they never sit above the
 * student's primary action: check-in code with Copy and Rotate, publish, cancel and the roster.
 */

import {
  Ban,
  Check,
  ChevronDown,
  Copy,
  Presentation,
  Radio,
  RotateCw,
  ScanLine,
  Users,
} from "lucide-react";
import type React from "react";
import { useId, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useCourseContext } from "../../context/CourseContext";
import { useCopyFeedback } from "../../hooks/useCopyFeedback";
import { useCancelEvent, usePublishEvent, useRotatePin } from "../../hooks/useEvents";
import { cn } from "../../lib/utils";
import type { CampusEvent } from "../../types";
import { Alert } from "../common/Alert";
import { Button } from "../common/Button";
import { Modal } from "../common/Modal";
import { OfficerRosterModal } from "./OfficerRosterModal";
import { PassScannerSheet } from "./PassScannerSheet";

/** Props for {@link EventOfficerTools}. */
export interface EventOfficerToolsProps {
  event: CampusEvent;
}

/**
 * The "Officer tools" section. It starts open for a draft, because publishing is the next step
 * for the officer, and collapsed otherwise. Render it only for officers and staff.
 *
 * @param props - The event being managed.
 * @returns The disclosure with its dialogs.
 */
export const EventOfficerTools: React.FC<EventOfficerToolsProps> = ({ event }) => {
  const panelId = useId();
  const [isOpen, setIsOpen] = useState(event.status === "draft");
  const { copied: copiedPin, copyFailed, copy } = useCopyFeedback();
  const [isRosterOpen, setIsRosterOpen] = useState(false);
  const [isCancelOpen, setIsCancelOpen] = useState(false);
  const [isScannerOpen, setIsScannerOpen] = useState(false);
  const navigate = useNavigate();
  const contextId = useCourseContext();

  const rotatePinMutation = useRotatePin();
  const publishMutation = usePublishEvent();
  const cancelMutation = useCancelEvent();

  const handleCopyPin = async () => {
    if (!event.checkin_pin) return;
    await copy(event.checkin_pin);
  };

  const closeCancel = () => {
    cancelMutation.reset();
    setIsCancelOpen(false);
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
            {event.status === "draft" && (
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
            <Button variant="outline" onClick={() => setIsRosterOpen(true)}>
              <Users className="size-4" aria-hidden="true" />
              <span>View Full Roster</span>
            </Button>
            {event.status === "published" && (
              <Button variant="tertiary" onClick={() => setIsCancelOpen(true)}>
                <Ban className="size-4" aria-hidden="true" />
                <span>Cancel event</span>
              </Button>
            )}
          </div>
          {publishMutation.isError && (
            <Alert variant="danger">{publishMutation.error.message}</Alert>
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
          <p className="text-body text-text">
            Everyone who registered will see <strong>{event.title}</strong> marked as cancelled.
          </p>
          <div className="flex items-center justify-end gap-2 border-t border-border pt-4">
            <Button variant="outline" onClick={closeCancel}>
              Keep event
            </Button>
            <Button
              variant="danger"
              isLoading={cancelMutation.isPending}
              onClick={() => cancelMutation.mutate(event.id, { onSuccess: closeCancel })}
            >
              Cancel this event
            </Button>
          </div>
        </div>
      </Modal>
    </section>
  );
};
