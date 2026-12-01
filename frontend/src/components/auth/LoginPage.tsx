/**
 * External SSO / LMS Login Page.
 */

import { useMutation, useQuery } from "@tanstack/react-query";
import { motion } from "motion/react";
import type React from "react";
import { useEffect } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { useAuth } from "../../hooks/useAuth";
import { useBrand } from "../../hooks/useBrand";
import { api, requestErrorMessage } from "../../lib/api";
import { readInlinedDemo } from "../../lib/demo";
import { tapScale } from "../../lib/motion";
import { Alert } from "../common/Alert";
import { buttonClasses } from "../common/Button";
import { Skeleton } from "../common/Skeleton";

/** Button text for each demo persona. The keys come from the server; the wording is ours. */
const DEMO_LABELS: Record<string, string> = {
  student: "Try as a student",
  officer: "Try as an officer",
  staff: "Try as staff",
};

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

  // Demo mode only: the server says so in the page, and then lists the people to sign in as.
  const demo = readInlinedDemo();
  const { data: demoPersonas } = useQuery({
    queryKey: ["demo", "personas"],
    queryFn: () => api.demo.getPersonas(),
    enabled: demo,
    retry: false,
    staleTime: Number.POSITIVE_INFINITY,
  });
  const demoSignIn = useMutation({
    mutationFn: (persona: string) => api.demo.signIn(persona),
    onSuccess: () => {
      // A full load, so the new session starts with empty caches.
      window.location.assign(next);
    },
  });
  const showDemo = Boolean(demoPersonas && demoPersonas.length > 0);

  // If already authenticated, redirect to next destination
  useEffect(() => {
    if (!isAuthLoading && user) {
      navigate(next, { replace: true });
    }
  }, [user, isAuthLoading, next, navigate]);

  const single = providers?.length === 1 ? providers[0] : undefined;
  const helper = showDemo
    ? "Choose a demo person to sign in as. No password is needed."
    : single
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
          {showDemo
            ? demoPersonas?.map((persona) => (
                <motion.button
                  key={persona.key}
                  type="button"
                  whileTap={tapScale}
                  disabled={demoSignIn.isPending}
                  onClick={() => demoSignIn.mutate(persona.key)}
                  className={buttonClasses("primary", "md", "w-full")}
                >
                  {DEMO_LABELS[persona.key] ?? `Try as ${persona.name}`}
                </motion.button>
              ))
            : null}
          {showDemo && demoSignIn.isError ? (
            <Alert variant="danger" title="Demo sign-in did not work">
              {requestErrorMessage(demoSignIn.error, "Try again.")}
            </Alert>
          ) : null}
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
          ) : showDemo ? null : (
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
