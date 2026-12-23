import { CircleAlert, CircleCheck, Info, TriangleAlert } from "lucide-react";
import type React from "react";
import { cn } from "../../lib/utils";

/** Semantic tone of an {@link Alert}. */
export type AlertVariant = "info" | "success" | "warning" | "danger";

/** Props for {@link Alert}. */
export interface AlertProps extends Omit<React.HTMLAttributes<HTMLDivElement>, "title"> {
  /** Tone; decides tint, icon and the default live-region role. */
  variant?: AlertVariant;
  /** Short bold lead line. */
  title?: React.ReactNode;
  /** Optional trailing action, usually a text or outline `Button` such as Retry. */
  action?: React.ReactNode;
  children?: React.ReactNode;
}

const STYLES: Record<AlertVariant, { box: string; Icon: typeof Info }> = {
  info: { box: "bg-info-bg text-info-text border-info/30", Icon: Info },
  success: { box: "bg-success-bg text-success-text border-success/30", Icon: CircleCheck },
  warning: { box: "bg-warning-bg text-warning-text border-warning/30", Icon: TriangleAlert },
  danger: { box: "bg-danger-bg text-danger-text border-danger/30", Icon: CircleAlert },
};

/**
 * Tinted message panel with an icon, so the tone is never carried by colour alone.
 *
 * Only `danger` announces itself (`role="alert"`); pass `role` to override. Use it for results and
 * errors that need the user's attention, not for decoration.
 *
 * @param props - Tone, optional title, body, action and div attributes.
 * @returns The alert markup.
 */
export const Alert: React.FC<AlertProps> = ({
  variant = "info",
  title,
  action,
  className,
  children,
  role,
  ...props
}) => {
  const { box, Icon } = STYLES[variant];
  return (
    <div
      role={role ?? (variant === "danger" ? "alert" : undefined)}
      className={cn("flex items-start gap-3 rounded-card border p-4 text-small", box, className)}
      {...props}
    >
      <Icon className="mt-0.5 size-5 shrink-0" aria-hidden="true" />
      <div className="min-w-0 flex-1 space-y-1 break-words">
        {title && <p className="font-semibold">{title}</p>}
        {children && <div>{children}</div>}
      </div>
      {action && <div className="shrink-0">{action}</div>}
    </div>
  );
};
