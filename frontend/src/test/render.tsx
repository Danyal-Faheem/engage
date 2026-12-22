import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { type RenderResult, render } from "@testing-library/react";
import { MotionConfig } from "motion/react";
import type React from "react";
import { MemoryRouter } from "react-router-dom";

/**
 * Renders a component inside the providers the app gives it: a fresh query client (no retries, so
 * errors show at once), a memory router, and motion with every animation skipped.
 *
 * @param ui - The element under test.
 * @param options - `route` is the URL the router starts at (default `/`).
 * @returns The Testing Library render result; `rerender` keeps the same providers.
 */
export function renderWithProviders(
  ui: React.ReactElement,
  { route = "/" }: { route?: string } = {},
): RenderResult {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });

  return render(ui, {
    wrapper: ({ children }) => (
      // Not reducedMotion="always": opacity would still animate and keep a closing dialog mounted.
      <MotionConfig skipAnimations>
        <QueryClientProvider client={queryClient}>
          <MemoryRouter initialEntries={[route]}>{children}</MemoryRouter>
        </QueryClientProvider>
      </MotionConfig>
    ),
  });
}
