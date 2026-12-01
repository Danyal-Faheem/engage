/**
 * External SSO / LMS Login Page.
 */

import { useQuery } from "@tanstack/react-query";
import { motion } from "motion/react";
import type React from "react";
import { useEffect } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { useAuth } from "../../hooks/useAuth";
import { useBrand } from "../../hooks/useBrand";
import { api } from "../../lib/api";
import { tapScale } from "../../lib/motion";
import { Alert } from "../common/Alert";
import { buttonClasses } from "../common/Button";
import { Skeleton } from "../common/Skeleton";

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

export const LoginPage: React.FC = () => {
  const [searchParams] = useSearchParams();
  const navigate = useNavigate();
  const next = sanitizeNextPath(searchParams.get("next"));

  const { user, isLoading: isAuthLoading } = useAuth();
  const brand = useBrand();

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

  const single = providers?.length === 1 ? providers[0] : undefined;
  const helper = single
    ? `Use your ${single.name} account.`
    : providers && providers.length > 1
      ? "Choose how you want to sign in."
      : "Use your institution or LMS account.";

  return (
    <div className="min-h-screen bg-surface-subtle flex flex-col justify-center items-center p-4">
      <main className="w-full max-w-sm space-y-6 rounded-card border border-border bg-surface p-6 sm:p-8">
        <div className="space-y-2">
          <p className="text-small font-semibold text-muted">{brand.name}</p>
          <h1 className="text-title text-text">Sign in to {brand.name}</h1>
          <p className="text-body text-muted">{helper}</p>
        </div>

        <div className="space-y-3">
          {isProvidersLoading ? (
            <Skeleton className="h-11 w-full rounded-control" />
          ) : providers && providers.length > 0 ? (
            providers.map((provider) => {
              const loginUrl = `/auth/login/${provider.id}/?next=${encodeURIComponent(next)}`;
              return (
                <motion.a
                  key={provider.id}
                  href={loginUrl}
                  whileTap={tapScale}
                  className={buttonClasses("primary", "md", "w-full")}
                >
                  Sign in with {provider.name}
                </motion.a>
              );
            })
          ) : (
            <Alert variant="warning" title="Sign-in is not available">
              Open Engage from your course in the LMS, or ask an administrator to enable sign-in.
            </Alert>
          )}
        </div>
      </main>
      <footer className="mt-6 text-center">
        <Link
          to="/accessibility"
          className="inline-flex min-h-11 items-center px-3 text-small font-semibold text-link underline-offset-4 hover:underline"
        >
          Accessibility
        </Link>
      </footer>
    </div>
  );
};
