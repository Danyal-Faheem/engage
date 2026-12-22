/**
 * Institution theme: brand (name and logo) for the shell, and the campus time zone.
 */

import { useQuery } from "@tanstack/react-query";
import { useEffect } from "react";
import { api } from "../lib/api";
import { applyTheme, DEFAULT_BRAND_NAME, readInlinedTheme, type ThemeConfig } from "../lib/theme";

const FALLBACK: ThemeConfig = {
  preset: "neutral",
  primary: null,
  logoUrl: null,
  name: DEFAULT_BRAND_NAME,
  campus_timezone: null,
};

/**
 * Returns the institution theme. The server inlines it in the page, so it is available on the
 * first render with no request. Without that (the Vite dev server), it is fetched from
 * `/api/v1/theme/` and applied once it arrives.
 *
 * @returns The theme to show in the header; a neutral "Engage" wordmark until one is known.
 */
export function useBrand(): ThemeConfig {
  const inlined = readInlinedTheme();
  const query = useQuery<ThemeConfig>({
    queryKey: ["theme"],
    queryFn: () => api.theme.get(),
    enabled: !inlined,
    staleTime: Number.POSITIVE_INFINITY,
    retry: false,
  });
  const fetched = query.data;
  useEffect(() => (fetched ? applyTheme(fetched) : undefined), [fetched]);
  return inlined ?? fetched ?? FALLBACK;
}
