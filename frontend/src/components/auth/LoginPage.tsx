/**
 * External SSO / LMS Login Page.
 */

import { useQuery } from "@tanstack/react-query";
import { ExternalLink, GraduationCap, LogIn, ShieldAlert } from "lucide-react";
import type React from "react";
import { useEffect } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { useAuth } from "../../hooks/useAuth";
import { api } from "../../lib/api";
import { Button } from "../common/Button";
import { Skeleton } from "../common/Skeleton";

/**
 * Geometric academic crest emblem SVG.
 */
const AcademicCrest: React.FC<{ className?: string }> = ({ className = "w-6 h-6" }) => (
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
 * Sanitizes redirect destination path to prevent open redirect vulnerabilities.
 * Ensures path starts with single '/', does not start with '//', does not contain backslashes,
 * and does not start with '/login'.
 *
 * @param raw - Raw destination string from query parameter.
 * @returns Safe relative path starting with single forward slash, or "/" if invalid.
 */
export function sanitizeNextPath(raw: string | null): string {
  if (
    !raw?.startsWith("/") ||
    raw.startsWith("//") ||
    raw.includes("\\") ||
    raw.startsWith("/login")
  ) {
    return "/";
  }
  return raw;
}

/** Compatibility alias for sanitizeNextPath. */
export const getSafeNextPath = sanitizeNextPath;

export const LoginPage: React.FC = () => {
  const [searchParams] = useSearchParams();
  const navigate = useNavigate();
  const next = sanitizeNextPath(searchParams.get("next"));

  const { user, isLoading: isAuthLoading } = useAuth();

  const { data: providers, isLoading: isProvidersLoading } = useQuery({
    queryKey: ["auth", "providers"],
    queryFn: () => api.auth.getProviders(),
    staleTime: 1000 * 60 * 5,
  });

  // If already authenticated, redirect to next destination
  useEffect(() => {
    if (!isAuthLoading && user) {
      navigate(next, { replace: true });
    }
  }, [user, isAuthLoading, next, navigate]);

  return (
    <div className="min-h-screen bg-stone-50 dark:bg-stone-950 flex flex-col justify-center items-center p-4 antialiased">
      <div className="max-w-md w-full bg-white dark:bg-stone-900 rounded-3xl p-8 border border-stone-200/90 dark:border-stone-800 shadow-xl space-y-8">
        {/* Crest & Title Header */}
        <div className="text-center space-y-3">
          <div className="w-14 h-14 rounded-2xl bg-stone-900 text-stone-50 dark:bg-stone-100 dark:text-stone-900 mx-auto flex items-center justify-center shadow-md">
            <AcademicCrest className="w-7 h-7" />
          </div>
          <div>
            <h1 className="text-2xl font-extrabold text-stone-900 dark:text-stone-50 tracking-tight">
              Engage Campus Life
            </h1>
            <p className="text-xs sm:text-sm text-stone-500 dark:text-stone-400 mt-1">
              Sign in with your campus credentials to access student organizations, events, and
              involvement.
            </p>
          </div>
        </div>

        {/* Login Providers List */}
        <div className="space-y-3">
          {isProvidersLoading ? (
            <div className="space-y-3">
              <Skeleton className="w-full h-12 rounded-xl" />
              <Skeleton className="w-full h-12 rounded-xl" />
            </div>
          ) : providers && providers.length > 0 ? (
            providers.map((provider) => {
              const loginUrl = `/auth/login/${provider.id}/?next=${encodeURIComponent(next)}`;
              return (
                <a key={provider.id} href={loginUrl} className="block w-full">
                  <Button
                    variant="primary"
                    className="w-full h-12 justify-center text-sm font-semibold rounded-xl shadow-xs"
                  >
                    {provider.kind === "moodle" ? (
                      <GraduationCap className="w-4 h-4 mr-2" aria-hidden="true" />
                    ) : (
                      <LogIn className="w-4 h-4 mr-2" />
                    )}
                    <span>Log in with {provider.name}</span>
                    <ExternalLink className="w-3.5 h-3.5 ml-2 opacity-60" />
                  </Button>
                </a>
              );
            })
          ) : (
            <div className="p-4 rounded-2xl bg-amber-500/10 border border-amber-500/20 text-center space-y-2">
              <ShieldAlert className="w-6 h-6 text-amber-600 dark:text-amber-400 mx-auto" />
              <p className="text-xs font-semibold text-amber-900 dark:text-amber-200">
                No external login providers enabled
              </p>
              <p className="text-[11px] text-amber-800/80 dark:text-amber-300/80">
                Please launch Engage through your LMS course or contact a campus administrator.
              </p>
            </div>
          )}
        </div>

        {/* Security & Footer Notice */}
        <div className="pt-4 border-t border-stone-100 dark:border-stone-800 text-center">
          <p className="text-[11px] text-stone-500 dark:text-stone-400">
            Protected by university single sign-on & PKCE OAuth2 authentication.
          </p>
        </div>
      </div>
    </div>
  );
};
