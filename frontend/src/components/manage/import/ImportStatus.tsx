/**
 * Where an import stands, as an icon and words.
 */

import { CircleAlert, CircleCheck, CircleX, Clock, Hourglass, TriangleAlert } from "lucide-react";
import type React from "react";
import {
  type ImportStage,
  importStage,
  type ResultTone,
  resultTone,
  stageLabel,
} from "../../../lib/imports";
import { cn } from "../../../lib/utils";
import type { ImportBatch } from "../../../types";

const RUNNING = { Icon: Hourglass, className: "text-info-text" };
const WAITING = { Icon: Clock, className: "text-warning-text" };
const FAILED = { Icon: CircleAlert, className: "text-danger-text" };

const LOOKS: Record<Exclude<ImportStage, "applied">, { Icon: typeof Clock; className: string }> = {
  reading: RUNNING,
  checking: RUNNING,
  applying: RUNNING,
  mapping: WAITING,
  review: WAITING,
  read_failed: FAILED,
  check_failed: FAILED,
  apply_failed: FAILED,
  expired: FAILED,
  cancelled: { Icon: CircleX, className: "text-muted" },
};

const RESULT_LOOKS: Record<ResultTone, { Icon: typeof Clock; className: string }> = {
  success: { Icon: CircleCheck, className: "text-success-text" },
  warning: { Icon: TriangleAlert, className: "text-warning-text" },
  danger: FAILED,
};

/**
 * The status text of an import.
 *
 * @param props - The import, and extra classes.
 * @returns The icon and the text.
 */
export const ImportStatus: React.FC<{ batch: ImportBatch; className?: string }> = ({
  batch,
  className,
}) => {
  const stage = importStage(batch);
  const look = stage === "applied" ? RESULT_LOOKS[resultTone(batch.counts)] : LOOKS[stage];
  return (
    <span className={cn("inline-flex items-center gap-1 text-small", look.className, className)}>
      <look.Icon className="size-4 shrink-0" aria-hidden="true" />
      {stageLabel(batch)}
    </span>
  );
};
