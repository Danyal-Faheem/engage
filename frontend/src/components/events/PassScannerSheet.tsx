/**
 * Officer scanner for attendee passes. Where the browser has BarcodeDetector, the camera reads a
 * pass and checks the attendee in. Everywhere, officers can search the roster and check someone
 * in by hand. The last five check-ins can be undone, which voids the attendance.
 */

import { Camera, Undo2 } from "lucide-react";
import type React from "react";
import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import {
  useEventRegistrations,
  useManagerCheckIn,
  useUpdateAttendance,
} from "../../hooks/useEvents";
import { ApiError } from "../../lib/api";
import { createQrDetector } from "../../lib/barcodeDetector";
import { formatClockTime } from "../../lib/eventTime";
import type { Attendance, CampusEvent } from "../../types";
import { Alert } from "../common/Alert";
import { Button } from "../common/Button";
import { Input } from "../common/Input";
import { Modal } from "../common/Modal";

/** Props for {@link PassScannerSheet}. */
export interface PassScannerSheetProps {
  /** The event being checked in to. */
  event: CampusEvent | null;
  /** Whether the sheet is open. */
  isOpen: boolean;
  /** Close handler. */
  onClose: () => void;
}

/** One check-in made from this sheet, kept so it can be undone. */
interface ScanRecord {
  key: string;
  registrationId: string;
  name: string;
  at: string;
  timezone: string;
  undone: boolean;
}

const MAX_RECENT_SCANS = 5;
const SCAN_INTERVAL_MS = 250;
const DUPLICATE_WINDOW_MS = 4_000;

/**
 * Explains a failed pass check-in in the server's words where it has them.
 *
 * @param error - The mutation error.
 * @returns A sentence the officer can act on.
 */
function scanErrorMessage(error: unknown): string {
  if (error instanceof ApiError && error.message) return error.message;
  return "That check-in did not go through. Try again.";
}

/**
 * Officer sheet for checking attendees in with passes or by search.
 *
 * @param props - The event, open state and close handler.
 * @returns The sheet, or null without an event.
 */
export const PassScannerSheet: React.FC<PassScannerSheetProps> = ({ event, isOpen, onClose }) => {
  const searchId = useId();
  const barcodeDetector = useMemo(() => createQrDetector(), []);
  const videoRef = useRef<HTMLVideoElement>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const lastScanRef = useRef<{ token: string; at: number } | null>(null);
  const [camera, setCamera] = useState<"off" | "starting" | "on" | "denied">("off");
  const [scanError, setScanError] = useState<string | null>(null);
  const [recent, setRecent] = useState<ScanRecord[]>([]);
  const [query, setQuery] = useState("");
  const [undoError, setUndoError] = useState<string | null>(null);

  const registrations = useEventRegistrations(isOpen ? event?.id : null);
  // `mutate` is stable across renders; the mutation object is not, so depend on `mutate` only.
  const { mutate: checkInMutate, isPending: isCheckInPending } = useManagerCheckIn();
  const { mutate: attendanceMutate, isPending: isAttendancePending } = useUpdateAttendance();

  const stopCamera = useCallback(() => {
    for (const track of streamRef.current?.getTracks() ?? []) track.stop();
    streamRef.current = null;
    if (videoRef.current) videoRef.current.srcObject = null;
    setCamera("off");
  }, []);

  useEffect(() => {
    if (!isOpen) {
      stopCamera();
      setQuery("");
      setScanError(null);
      setUndoError(null);
    }
    return stopCamera;
  }, [isOpen, stopCamera]);

  const addRecord = useCallback((record: Attendance) => {
    const next: ScanRecord = {
      key: record.id,
      registrationId: record.registration.id,
      name: record.registration.user.display_name,
      at: record.checked_in_at,
      timezone: record.registration.event.timezone,
      undone: false,
    };
    setRecent((current) =>
      [next, ...current.filter((item) => item.key !== next.key)].slice(0, MAX_RECENT_SCANS),
    );
  }, []);

  const checkInWithToken = useCallback(
    (token: string) => {
      if (!event) return;
      const now = Date.now();
      const last = lastScanRef.current;
      if (last && last.token === token && now - last.at < DUPLICATE_WINDOW_MS) return;
      lastScanRef.current = { token, at: now };
      setScanError(null);
      checkInMutate(
        { eventId: event.id, passToken: token },
        {
          onSuccess: addRecord,
          onError: (error) => setScanError(scanErrorMessage(error)),
        },
      );
    },
    [addRecord, checkInMutate, event],
  );

  useEffect(() => {
    if (camera !== "on" || !barcodeDetector) return;
    let active = true;
    let timer: number | undefined;
    const scanFrame = async () => {
      const video = videoRef.current;
      if (active && video && video.readyState >= 2) {
        try {
          const found = await barcodeDetector.detect(video);
          for (const code of found) checkInWithToken(code.rawValue);
        } catch {
          // A frame that does not decode is not an error; the next frame is tried.
        }
      }
      if (active) timer = window.setTimeout(scanFrame, SCAN_INTERVAL_MS);
    };
    void scanFrame();
    return () => {
      active = false;
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [barcodeDetector, camera, checkInWithToken]);

  const startCamera = async () => {
    if (!navigator.mediaDevices?.getUserMedia) {
      setCamera("denied");
      return;
    }
    setCamera("starting");
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: "environment" },
        audio: false,
      });
      streamRef.current = stream;
      if (videoRef.current) {
        videoRef.current.srcObject = stream;
        await videoRef.current.play();
      }
      setCamera("on");
    } catch {
      stopCamera();
      setCamera("denied");
    }
  };

  const checkInByRegistration = (registrationId: string) => {
    if (!event) return;
    setScanError(null);
    checkInMutate(
      { eventId: event.id, registrationId },
      {
        onSuccess: addRecord,
        onError: (error) => setScanError(scanErrorMessage(error)),
      },
    );
  };

  const undo = (record: ScanRecord) => {
    if (!event) return;
    setUndoError(null);
    attendanceMutate(
      { eventId: event.id, action: "void", registrationId: record.registrationId },
      {
        onSuccess: () =>
          setRecent((current) =>
            current.map((item) => (item.key === record.key ? { ...item, undone: true } : item)),
          ),
        onError: (error) => setUndoError(scanErrorMessage(error)),
      },
    );
  };

  if (!event) return null;

  const needle = query.trim().toLowerCase();
  const matches = (registrations.data ?? [])
    .filter((row) => row.status === "registered")
    .filter((row) => needle === "" || row.user.display_name.toLowerCase().includes(needle))
    .slice(0, 10);

  return (
    <Modal
      isOpen={isOpen}
      onClose={onClose}
      title="Scan passes"
      subtitle={event.title}
      maxWidth="md"
    >
      <div data-density="compact" className="flex flex-col gap-5">
        {barcodeDetector ? (
          <section aria-label="Camera" className="space-y-3">
            {camera === "off" && (
              <>
                <p className="text-small text-muted">
                  The camera is used only to read pass codes on this screen. Nothing from it is
                  saved.
                </p>
                <Button variant="outline" onClick={() => void startCamera()}>
                  <Camera className="size-4" aria-hidden="true" />
                  <span>Start camera</span>
                </Button>
              </>
            )}
            {camera === "starting" && (
              <p className="text-small text-muted">Starting the camera...</p>
            )}
            {camera === "denied" && (
              <Alert variant="warning">
                The camera is not available. Allow camera access in your browser settings, or search
                for the attendee below.
              </Alert>
            )}
            <video
              ref={videoRef}
              muted
              playsInline
              aria-label="Camera preview"
              className={camera === "on" ? "w-full rounded-control bg-surface-subtle" : "hidden"}
            />
          </section>
        ) : (
          <Alert variant="info">
            This browser cannot read passes with its camera. Search for the attendee below.
          </Alert>
        )}

        {scanError && <Alert variant="danger">{scanError}</Alert>}

        <section aria-label="Search attendees" className="space-y-3">
          <label htmlFor={searchId} className="text-small text-muted">
            Search attendee
          </label>
          <Input
            id={searchId}
            type="search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Type a name"
            autoComplete="off"
          />
          {registrations.isPending && <p className="text-small text-muted">Loading attendees...</p>}
          {!registrations.isPending && matches.length === 0 && (
            <p className="text-small text-muted">No registered attendees match that search.</p>
          )}
          <ul className="divide-y divide-border rounded-control border border-border">
            {matches.map((row) => (
              <li key={row.id} className="flex items-center justify-between gap-3 px-3 py-2">
                <span className="min-w-0 truncate text-body text-text">
                  {row.user.display_name}
                </span>
                <Button
                  size="sm"
                  variant="outline"
                  isLoading={isCheckInPending}
                  onClick={() => checkInByRegistration(row.id)}
                >
                  Check in
                </Button>
              </li>
            ))}
          </ul>
        </section>

        <section aria-label="Last scans" className="space-y-2">
          <h3 className="text-subheading text-text">Last scans</h3>
          {recent.length === 0 && (
            <p className="text-small text-muted">Check-ins from this sheet appear here.</p>
          )}
          {undoError && <Alert variant="danger">{undoError}</Alert>}
          <ul className="divide-y divide-border">
            {recent.map((record) => (
              <li key={record.key} className="flex items-center justify-between gap-3 py-2">
                <div className="min-w-0">
                  <p className="truncate text-body text-text">{record.name}</p>
                  <p className="text-small text-muted">
                    {record.undone
                      ? "Undone"
                      : `Checked in at ${formatClockTime(record.at, record.timezone)}`}
                  </p>
                </div>
                {!record.undone && (
                  <Button
                    size="sm"
                    variant="tertiary"
                    isLoading={isAttendancePending}
                    onClick={() => undo(record)}
                  >
                    <Undo2 className="size-4" aria-hidden="true" />
                    <span>Undo</span>
                    <span className="sr-only"> check-in for {record.name}</span>
                  </Button>
                )}
              </li>
            ))}
          </ul>
        </section>
      </div>
    </Modal>
  );
};
