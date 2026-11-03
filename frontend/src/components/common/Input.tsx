import { Search, X } from "lucide-react";
import React from "react";
import { cn } from "../../lib/utils";

export interface InputProps extends React.InputHTMLAttributes<HTMLInputElement> {
  icon?: React.ReactNode;
  onClear?: () => void;
}

/**
 * Text and search input field with subtle borders and smooth focus transitions.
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
            "w-full bg-surface-subtle text-text placeholder:text-muted text-sm rounded-xl py-2.5 transition-all duration-200 outline-none border border-transparent focus:border-control focus:bg-surface-raised",
            icon ? "pl-10" : "pl-3.5",
            onClear && value ? "pr-9" : "pr-3.5",
            className,
          )}
          {...props}
        />
        {onClear && value && (
          <button
            type="button"
            onClick={onClear}
            className="absolute right-3 p-1 rounded-full text-muted hover:text-muted transition-colors"
          >
            <X className="w-3.5 h-3.5" />
          </button>
        )}
      </div>
    );
  },
);

Input.displayName = "Input";

/**
 * Pre-configured Search input variant.
 */
export const SearchInput = React.forwardRef<HTMLInputElement, Omit<InputProps, "icon">>(
  (props, ref) => {
    return <Input ref={ref} icon={<Search className="w-4 h-4" />} {...props} />;
  },
);

SearchInput.displayName = "SearchInput";
