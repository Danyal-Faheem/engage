/**
 * LTI Deep Linking picker (/deep-link/:sessionId). An instructor opens it from the LMS to choose the
 * clubs or events to place into course content. Submitting signs the choice and sends the browser
 * back to the LMS through Engage's return page.
 */

import { AlertCircle, CalendarDays, Check, Users } from "lucide-react";
import { motion } from "motion/react";
import type React from "react";
import { useEffect, useRef, useState } from "react";
import { useParams } from "react-router-dom";
import {
  type DeepLinkCandidateType,
  useDeepLinkCandidates,
  useDeepLinkSession,
  useRespondDeepLink,
} from "../../hooks/useDeepLink";
import { ApiError, setDeepLinkToken } from "../../lib/api";
import { fluidSpring, tapScale } from "../../lib/motion";
import { cn } from "../../lib/utils";
import type { DeepLinkCandidate } from "../../types";
import { Badge } from "../common/Badge";
import { Button } from "../common/Button";
import { EmptyState } from "../common/EmptyState";
import { SearchInput } from "../common/Input";
import { Skeleton } from "../common/Skeleton";

/** One chosen item, as the respond endpoint expects it. */
interface PickedItem {
  type: DeepLinkCandidateType;
  id: string;
  title: string;
}

const LISTBOX_ID = "deep-link-options";

/** Segmented control options: which kind of item the list shows. */
const KINDS: { value: DeepLinkCandidateType; label: string }[] = [
  { value: "org", label: "Clubs" },
  { value: "event", label: "Events" },
];

/**
 * Moves focus between sibling options with the arrow keys, and toggles the focused option on
 * Space or Enter.
 *
 * @param event - Keyboard event from an option.
 * @param onToggle - Selection toggle for the option.
 */
function handleOptionKey(event: React.KeyboardEvent<HTMLElement>, onToggle: () => void): void {
  const option = event.currentTarget;
  if (event.key === "ArrowDown" || event.key === "ArrowUp") {
    event.preventDefault();
    const siblings = Array.from(
      option.parentElement?.querySelectorAll<HTMLElement>('[role="option"]') ?? [],
    );
    const index = siblings.indexOf(option);
    const next = event.key === "ArrowDown" ? siblings[index + 1] : siblings[index - 1];
    next?.focus();
  } else if (event.key === " " || event.key === "Enter") {
    event.preventDefault();
    onToggle();
  }
}

/**
 * Posts the signed Deep Linking response to the LMS return URL from inside the frame.
 *
 * @param action - LMS return URL from the respond endpoint.
 * @param jwt - Signed Deep Linking response.
 */
function postSignedResponse(action: string, jwt: string): void {
  const form = document.createElement("form");
  form.method = "post";
  form.action = action;
  const input = document.createElement("input");
  input.type = "hidden";
  input.name = "JWT";
  input.value = jwt;
  form.appendChild(input);
  document.body.appendChild(form);
  form.submit();
}

/**
 * The framed picker route (/lti/deep-link/:token/picker). The LMS shows it in a modal iframe, so
 * it authenticates with the URL token instead of a session and renders without the app shell.
 *
 * @returns Deep link picker for the framed session.
 */
export const FramedDeepLinkPicker: React.FC = () => {
  const { token } = useParams<{ token: string }>();
  // Set during render so the first API request already carries the header.
  setDeepLinkToken(token ?? null);
  return (
    <div className="min-h-screen bg-stone-50 dark:bg-stone-950 text-stone-900 dark:text-stone-100 px-4 py-6 antialiased">
      <DeepLinkPicker framedSessionId="current" />
    </div>
  );
};

/**
 * The picker screen. Selection persists across the Clubs and Events views. With one item allowed,
 * a new choice replaces the old one, which the footer states.
 *
 * @returns Deep link picker page.
 */
export const DeepLinkPicker: React.FC<{ framedSessionId?: string }> = ({ framedSessionId }) => {
  const params = useParams<{ sessionId: string }>();
  const sessionId = framedSessionId ?? params.sessionId;
  const session = useDeepLinkSession(sessionId);
  const respond = useRespondDeepLink(sessionId ?? "");

  const [kind, setKind] = useState<DeepLinkCandidateType>("org");
  const [search, setSearch] = useState("");
  const [debouncedSearch, setDebouncedSearch] = useState("");
  const [picked, setPicked] = useState<PickedItem[]>([]);
  const footerButtonRef = useRef<HTMLButtonElement>(null);
  // Set when a single choice was made; focus waits until the footer button is enabled.
  const focusFooterAfterPick = useRef(false);

  useEffect(() => {
    const timer = setTimeout(() => setDebouncedSearch(search), 250);
    return () => clearTimeout(timer);
  }, [search]);

  useEffect(() => {
    if (focusFooterAfterPick.current && picked.length > 0) {
      focusFooterAfterPick.current = false;
      footerButtonRef.current?.focus();
    }
  }, [picked]);

  const candidates = useDeepLinkCandidates(sessionId, kind, debouncedSearch.trim());

  if (session.isPending) {
    return (
      <div className="max-w-2xl mx-auto space-y-4">
        <Skeleton className="h-8 w-64 rounded-lg" />
        <Skeleton className="h-10 w-full rounded-xl" />
        <Skeleton className="h-16 w-full rounded-2xl" />
      </div>
    );
  }

  const expired =
    session.error instanceof ApiError &&
    (session.error.status === 404 || (Boolean(framedSessionId) && session.error.status === 401));
  if (expired) {
    return (
      <div className="max-w-md mx-auto pt-10">
        <EmptyState
          icon={<AlertCircle className="w-6 h-6 text-stone-500 dark:text-stone-400" />}
          title="This selection has expired"
          description="Deep links are open for a short time and can be used once. Start again from your course to choose content."
        />
      </div>
    );
  }
  if (session.isError || !session.data) {
    return (
      <div
        role="alert"
        className="max-w-md mx-auto mt-10 rounded-2xl p-6 bg-rose-50 dark:bg-rose-950/30 border border-rose-200 dark:border-rose-900/60 text-sm text-rose-800 dark:text-rose-200"
      >
        The picker could not be loaded. Reload the page to try again.
      </div>
    );
  }

  const { accept_multiple: acceptMultiple, context } = session.data;
  const items = candidates.data?.pages.flatMap((page) => page.results) ?? [];

  const isPicked = (candidate: DeepLinkCandidate): boolean =>
    picked.some((item) => item.type === candidate.type && item.id === candidate.id);

  const toggle = (candidate: DeepLinkCandidate) => {
    const item: PickedItem = {
      type: candidate.type === "event" ? "event" : "org",
      id: candidate.id,
      title: candidate.title,
    };
    setPicked((previous) => {
      const already = previous.some((entry) => entry.type === item.type && entry.id === item.id);
      if (already) {
        return previous.filter((entry) => !(entry.type === item.type && entry.id === item.id));
      }
      return acceptMultiple ? [...previous, item] : [item];
    });
    // With a single choice the next step is the footer button, so move focus there once it enables.
    if (!acceptMultiple) {
      focusFooterAfterPick.current = true;
    }
  };

  const submit = () => {
    if (picked.length === 0) return;
    respond.mutate(
      { items: picked.map(({ type, id }) => ({ type, id })) },
      {
        onSuccess: (response) => {
          if (framedSessionId) {
            // Framed picker: there is no session for the top-level return page, so the frame
            // posts the signed response to the LMS itself.
            postSignedResponse(response.form_action, response.jwt);
            return;
          }
          // The top-level return page auto-posts the signed response to the LMS. The respond
          // endpoint returns only the signed form, so the return path is built from the session.
          window.location.assign(`/lti/deep-link/${sessionId}/return/`);
        },
      },
    );
  };

  const heading = context?.title ? `Add to ${context.title}` : "Add to your course";
  const listLabel = kind === "org" ? "Clubs" : "Events";

  return (
    <div className="max-w-2xl mx-auto space-y-6 pb-4">
      <header className="space-y-1.5">
        <h1 className="text-2xl sm:text-3xl font-extrabold text-stone-900 dark:text-stone-50 tracking-tight">
          {heading}
        </h1>
        <p className="text-sm text-stone-600 dark:text-stone-300">
          {acceptMultiple ? "Choose any number of clubs and events." : "Choose one club or event."}{" "}
          Students reach it from this course.
        </p>
      </header>

      <div className="flex flex-col sm:flex-row sm:items-center gap-3">
        <fieldset className="inline-flex self-start rounded-xl bg-stone-100 dark:bg-stone-800 p-1 m-0 min-w-0 border-0">
          <legend className="sr-only">Kind of item</legend>
          {KINDS.map((option) => (
            <button
              key={option.value}
              type="button"
              aria-pressed={kind === option.value}
              onClick={() => {
                setKind(option.value);
                setSearch("");
                setDebouncedSearch("");
              }}
              className={cn(
                "px-3.5 py-1.5 rounded-lg text-xs font-semibold transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-stone-400",
                kind === option.value
                  ? "bg-white dark:bg-stone-900 text-stone-900 dark:text-stone-100 shadow-xs"
                  : "text-stone-600 dark:text-stone-300 hover:text-stone-900 dark:hover:text-stone-100",
              )}
            >
              {option.label}
            </button>
          ))}
        </fieldset>
        <div className="sm:flex-1 sm:max-w-xs">
          <SearchInput
            placeholder={kind === "org" ? "Search clubs" : "Search events"}
            aria-label={kind === "org" ? "Search clubs" : "Search events"}
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            onClear={() => {
              setSearch("");
              setDebouncedSearch("");
            }}
          />
        </div>
      </div>

      {candidates.isError ? (
        <div
          role="alert"
          className="rounded-2xl p-4 bg-rose-50 dark:bg-rose-950/30 border border-rose-200 dark:border-rose-900/60 text-xs text-rose-800 dark:text-rose-200 flex items-center justify-between gap-3"
        >
          <span>{listLabel} could not be loaded.</span>
          <Button
            variant="outline"
            size="sm"
            onClick={() => candidates.refetch()}
            className="text-xs"
          >
            Retry
          </Button>
        </div>
      ) : candidates.isPending ? (
        <div className="space-y-2">
          <Skeleton className="h-16 w-full rounded-2xl" />
          <Skeleton className="h-16 w-full rounded-2xl" />
          <Skeleton className="h-16 w-full rounded-2xl" />
        </div>
      ) : items.length === 0 ? (
        <EmptyState
          icon={<Users className="w-6 h-6 text-stone-500 dark:text-stone-400" />}
          title={`No ${listLabel.toLowerCase()} found`}
          description={
            debouncedSearch
              ? `Nothing matched “${debouncedSearch}”. Try a different search.`
              : `There are no ${listLabel.toLowerCase()} you can add here yet.`
          }
        />
      ) : (
        <>
          <div
            id={LISTBOX_ID}
            role="listbox"
            aria-label={`${listLabel} you can add`}
            aria-multiselectable={acceptMultiple || undefined}
            className="space-y-2"
          >
            {items.map((candidate) => {
              const selected = isPicked(candidate);
              const subtitle =
                candidate.type === "event"
                  ? [candidate.organization_name, candidate.text].filter(Boolean).join(" · ")
                  : candidate.text;
              return (
                <motion.div
                  key={`${candidate.type}-${candidate.id}`}
                  role="option"
                  aria-selected={selected}
                  tabIndex={0}
                  whileTap={tapScale}
                  onClick={() => toggle(candidate)}
                  onKeyDown={(event) => handleOptionKey(event, () => toggle(candidate))}
                  className={cn(
                    "flex items-center justify-between gap-4 rounded-2xl border p-4 cursor-pointer transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-stone-400",
                    selected
                      ? "bg-stone-900 border-stone-900 text-stone-50 dark:bg-stone-100 dark:border-stone-100 dark:text-stone-900"
                      : "bg-white dark:bg-stone-900 border-stone-200/90 dark:border-stone-800 hover:bg-stone-50 dark:hover:bg-stone-800/60 text-stone-900 dark:text-stone-100",
                  )}
                >
                  <div className="min-w-0 space-y-1">
                    <div className="flex items-center gap-2 flex-wrap">
                      <span className="text-sm font-semibold truncate">{candidate.title}</span>
                      {candidate.type === "org" && candidate.kind === "course_space" && (
                        <Badge variant="course_space" size="sm">
                          Course space
                        </Badge>
                      )}
                    </div>
                    {subtitle && (
                      <p
                        className={cn(
                          "flex items-center gap-1.5 text-xs truncate",
                          selected
                            ? "text-stone-300 dark:text-stone-600"
                            : "text-stone-600 dark:text-stone-300",
                        )}
                      >
                        {candidate.type === "event" && (
                          <CalendarDays className="w-3.5 h-3.5 flex-shrink-0" />
                        )}
                        <span className="truncate">{subtitle}</span>
                      </p>
                    )}
                  </div>
                  <motion.span
                    aria-hidden="true"
                    animate={{ scale: selected ? 1 : 0.6, opacity: selected ? 1 : 0.4 }}
                    transition={fluidSpring}
                    className={cn(
                      "flex h-7 w-7 flex-shrink-0 items-center justify-center rounded-full border",
                      selected
                        ? "bg-emerald-500 border-emerald-500 text-white"
                        : "border-stone-300 dark:border-stone-600 text-transparent",
                    )}
                  >
                    <Check className="w-4 h-4" />
                  </motion.span>
                </motion.div>
              );
            })}
          </div>

          {candidates.hasNextPage && (
            <div className="flex justify-center">
              <Button
                variant="outline"
                size="sm"
                isLoading={candidates.isFetchingNextPage}
                onClick={() => candidates.fetchNextPage()}
                className="text-xs"
              >
                Load more
              </Button>
            </div>
          )}
        </>
      )}

      {/* Sticky footer: the count, the replace rule and the submit action. */}
      <div className="sticky bottom-0 -mx-4 sm:-mx-6 lg:-mx-8 px-4 sm:px-6 lg:px-8 py-4 bg-white/85 dark:bg-stone-900/85 backdrop-blur-md border-t border-stone-200/80 dark:border-stone-800 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
        <div className="min-w-0">
          <p
            aria-live="polite"
            className="text-sm font-semibold text-stone-900 dark:text-stone-100"
          >
            {picked.length === 0
              ? "Nothing selected"
              : picked.length === 1
                ? `1 selected: ${picked[0]?.title}`
                : `${picked.length} selected`}
          </p>
          <p className="text-xs text-stone-600 dark:text-stone-300">
            Replaces anything previously chosen for this component.
          </p>
          {respond.isError && (
            <p role="alert" className="text-xs text-rose-700 dark:text-rose-300 mt-1">
              {respond.error.message}
            </p>
          )}
        </div>
        <Button
          ref={footerButtonRef}
          disabled={picked.length === 0}
          isLoading={respond.isPending}
          onClick={submit}
          className="text-sm sm:flex-shrink-0"
        >
          Add to course
        </Button>
      </div>
    </div>
  );
};
