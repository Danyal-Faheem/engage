import { Search, X } from "lucide-react";
import React from "react";
import { cn } from "../../lib/utils";

/** Props for {@link Input}. */
export interface InputProps extends React.InputHTMLAttributes<HTMLInputElement> {
  /** Decorative leading icon. */
  icon?: React.ReactNode;
  /** When set and the field has a value, shows a clear button (44px on touch). */
  onClear?: () => void;
}

/**
 * Text and search input: white fill, 1px control border (never transparent), 16px text so iOS
 * does not zoom, 40px tall (44px on touch). Focus uses the global dual ring.
 */
export const Input = React.forwardRef<HTMLInputElement, InputProps>(
  ({ className, icon, onClear, value, ...props }, ref) => {
    return (
      <div className="relative flex items-center w-full">
        {icon && (
          <div className="absolute left-3.5 text-muted pointer-events-none flex items-center justify-center">
            {icon}
          </div>
        )}
        <input
          ref={ref}
          value={value}
          className={cn(
            "w-full min-h-(--control-height) pointer-coarse:min-h-(--control-height-touch) bg-surface text-text placeholder:text-muted text-body rounded-control py-2 transition-colors border border-control focus:border-primary aria-[invalid=true]:border-danger disabled:bg-surface-subtle disabled:text-muted",
            icon ? "pl-10" : "pl-3.5",
            onClear && value ? "pr-10" : "pr-3.5",
            className,
          )}
          {...props}
        />
        {onClear && value && (
          <button
            type="button"
            onClick={onClear}
            aria-label="Clear"
            className="absolute right-0 flex size-8 pointer-coarse:size-(--control-height-touch) items-center justify-center rounded-control text-muted hover:text-text transition-colors"
          >
            <X className="size-4" aria-hidden="true" />
          </button>
        )}
      </div>
    );
  },
);

Input.displayName = "Input";

/**
 * Input with a leading search icon.
 */
export const SearchInput = React.forwardRef<HTMLInputElement, Omit<InputProps, "icon">>(
  (props, ref) => {
    return <Input ref={ref} icon={<Search className="size-4" aria-hidden="true" />} {...props} />;
  },
);

SearchInput.displayName = "SearchInput";
