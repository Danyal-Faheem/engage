/**
 * Where an import stands, as an icon and words.
 */

import { CircleAlert, CircleCheck, CircleX, Clock, Hourglass } from "lucide-react";
import type React from "react";
import { type ImportStage, STAGE_LABELS } from "../../../lib/imports";
import { cn } from "../../../lib/utils";

const RUNNING = { Icon: Hourglass, className: "text-info-text" };
const WAITING = { Icon: Clock, className: "text-warning-text" };
const FAILED = { Icon: CircleAlert, className: "text-danger-text" };

const LOOKS: Record<ImportStage, { Icon: typeof Clock; className: string }> = {
  reading: RUNNING,
  checking: RUNNING,
  applying: RUNNING,
  mapping: WAITING,
  review: WAITING,
  applied: { Icon: CircleCheck, className: "text-success-text" },
  read_failed: FAILED,
  check_failed: FAILED,
  apply_failed: FAILED,
  expired: FAILED,
  cancelled: { Icon: CircleX, className: "text-muted" },
};

/**
 * The status text of an import.
 *
 * @param props - The stage, and extra classes.
 * @returns The icon and the text.
 */
export const ImportStatus: React.FC<{ stage: ImportStage; className?: string }> = ({
  stage,
  className,
}) => {
  const look = LOOKS[stage];
  return (
    <span className={cn("inline-flex items-center gap-1 text-small", look.className, className)}>
      <look.Icon className="size-4 shrink-0" aria-hidden="true" />
      {STAGE_LABELS[stage]}
    </span>
  );
};
