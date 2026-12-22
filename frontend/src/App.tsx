/**
 * Main application router and root provider setup for Engage.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MotionConfig } from "motion/react";
import { lazy, Suspense } from "react";
import {
  BrowserRouter,
  Link,
  Navigate,
  Outlet,
  Route,
  Routes,
  useLocation,
  useParams,
} from "react-router-dom";
import { LoginPage } from "./components/auth/LoginPage";
import { ClubDirectory } from "./components/clubs/ClubDirectory";
import { ClubProfileView } from "./components/clubs/ClubProfileView";
import { ClubReportsPage } from "./components/clubs/ClubReportsPage";
import { CourseContextHome } from "./components/clubs/CourseContextHome";
import { StartClubPage } from "./components/clubs/StartClubPage";
import { AccessibilityPage } from "./components/common/AccessibilityPage";
import { DemoBanner } from "./components/common/DemoBanner";
import { ErrorBoundary } from "./components/common/ErrorBoundary";
import { NotFoundPage } from "./components/common/NotFoundPage";
import { UnreachablePage } from "./components/common/UnreachablePage";
import { DeepLinkPicker, FramedDeepLinkPicker } from "./components/deeplink/DeepLinkPicker";
import { EventDetailView } from "./components/events/EventDetailView";
import { EventPoster } from "./components/events/EventPoster";
import { EventsFeed } from "./components/events/EventsFeed";
import { PresentCheckIn } from "./components/events/PresentCheckIn";
import { StudentCheckIn } from "./components/events/StudentCheckIn";
import { MyInvolvementView } from "./components/involvement/MyInvolvementView";
import { MySettingsView } from "./components/involvement/MySettingsView";
import { ClubReviewQueuePage } from "./components/manage/ClubReviewQueuePage";
import { ContentReportQueuePage } from "./components/manage/ContentReportQueuePage";
import { CreateClubPage } from "./components/manage/CreateClubPage";
import { CreateEventPage } from "./components/manage/CreateEventPage";
import { EditEventPage } from "./components/manage/EditEventPage";
import { EventReviewPage } from "./components/manage/EventReviewPage";
import { ManageLoading, RequireEventManager, RequireStaff } from "./components/manage/ManageGuards";
import { ReportsPage } from "./components/manage/ReportsPage";
import { PublicRecordPage } from "./components/record/PublicRecordPage";
import { StudentRecordPage } from "./components/record/StudentRecordPage";
import { Header } from "./components/shell/Header";
import { CourseContext } from "./context/CourseContext";
import { useAuth } from "./hooks/useAuth";

// Few people open these pages, so their code loads only when somebody does.
const ImportPages = lazy(async () => ({
  default: (await import("./components/manage/import/ImportPages")).ImportPages,
}));
const SetupHealthPage = lazy(async () => ({
  default: (await import("./components/manage/SetupHealthPage")).SetupHealthPage,
}));

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      refetchOnWindowFocus: false,
      retry: 1,
    },
  },
});

/**
 * Redirects legacy /organizations paths to canonical /clubs equivalents.
 */
function LegacyOrgRedirect() {
  const { slug, contextId } = useParams<{ slug: string; contextId?: string }>();
  if (!slug) {
    return <Navigate to={contextId ? `/c/${contextId}` : "/"} replace />;
  }
  return <Navigate to={contextId ? `/c/${contextId}/clubs/${slug}` : `/clubs/${slug}`} replace />;
}

/**
 * Main application shell layout with sticky Header, responsive container,
 * and active LTI course context detection from URL. Every product route renders inside it,
 * so the auth gate here sends anonymous visitors to /login with the requested path as `next`.
 * A session check that got no answer keeps the shell and the URL, and offers another try.
 */
function AppShell() {
  const location = useLocation();
  const { status } = useAuth();
  const match = location.pathname.match(/^\/c\/([^/]+)/);
  const contextId = match?.[1] ? decodeURIComponent(match[1]) : null;

  if (status === "loading") {
    return <div aria-busy="true" className="min-h-screen bg-surface-subtle" />;
  }
  if (status === "signed-out") {
    const next = encodeURIComponent(location.pathname + location.search);
    return <Navigate to={`/login?next=${next}`} replace />;
  }

  return (
    <CourseContext.Provider value={contextId}>
      <div className="min-h-screen bg-surface-subtle text-text flex flex-col antialiased">
        <Header />
        <main className="flex-1 max-w-7xl w-full mx-auto px-4 sm:px-6 lg:px-8 py-8 pb-16">
          {status === "unreachable" ? <UnreachablePage /> : <Outlet />}
        </main>
        <footer className="print:hidden border-t border-border bg-surface py-4">
          <div className="mx-auto flex max-w-7xl items-center justify-end px-4 text-small text-muted sm:px-6 lg:px-8">
            <Link
              to="/accessibility"
              className="inline-flex min-h-11 items-center text-link underline-offset-4 hover:underline"
            >
              Accessibility
            </Link>
          </div>
        </footer>
      </div>
    </CourseContext.Provider>
  );
}

export default function App() {
  return (
    <ErrorBoundary>
      <MotionConfig reducedMotion="user">
        <QueryClientProvider client={queryClient}>
          <BrowserRouter>
            <DemoBanner />
            <Routes>
              {/* Standalone Login Screen */}
              <Route path="/login" element={<LoginPage />} />

              {/* Public Accessibility Statement (reachable signed-in or signed-out) */}
              <Route path="/accessibility" element={<AccessibilityPage />} />

              {/* Shared involvement record: read-only, reached by a link, no sign-in or shell */}
              <Route path="/record/:token" element={<PublicRecordPage />} />

              {/* Framed LTI Deep Linking picker: token-scoped, no session, no app shell */}
              <Route path="/lti/deep-link/:token/picker" element={<FramedDeepLinkPicker />} />

              {/* Application Shell Routes */}
              <Route element={<AppShell />}>
                {/* Global Campus Directory & Events */}
                <Route path="/" element={<ClubDirectory />} />
                <Route path="/clubs/:slug" element={<ClubProfileView />} />
                <Route path="/clubs/:slug/reports" element={<ClubReportsPage />} />
                <Route path="/club-applications/new" element={<StartClubPage />} />
                <Route path="/club-applications/:applicationId" element={<StartClubPage />} />
                <Route
                  path="/manage/club-reviews"
                  element={
                    <RequireStaff>
                      <ClubReviewQueuePage />
                    </RequireStaff>
                  }
                />
                <Route
                  path="/manage/clubs/new"
                  element={
                    <RequireStaff>
                      <CreateClubPage />
                    </RequireStaff>
                  }
                />
                <Route
                  path="/manage/events/new"
                  element={
                    <RequireEventManager>
                      <CreateEventPage />
                    </RequireEventManager>
                  }
                />
                <Route
                  path="/manage/events/:id/edit"
                  element={
                    <RequireEventManager>
                      <EditEventPage />
                    </RequireEventManager>
                  }
                />
                <Route
                  path="/manage/event-review"
                  element={
                    <RequireStaff>
                      <EventReviewPage />
                    </RequireStaff>
                  }
                />
                <Route
                  path="/manage/reports"
                  element={
                    <RequireStaff>
                      <ReportsPage />
                    </RequireStaff>
                  }
                />
                <Route
                  path="/manage/flagged-content"
                  element={
                    <RequireStaff>
                      <ContentReportQueuePage />
                    </RequireStaff>
                  }
                />
                <Route
                  path="/manage/import/*"
                  element={
                    <RequireStaff>
                      <Suspense fallback={<ManageLoading />}>
                        <ImportPages />
                      </Suspense>
                    </RequireStaff>
                  }
                />
                <Route
                  path="/manage/setup"
                  element={
                    <RequireStaff>
                      <Suspense fallback={<ManageLoading />}>
                        <SetupHealthPage />
                      </Suspense>
                    </RequireStaff>
                  }
                />
                <Route path="/organizations" element={<Navigate to="/" replace />} />
                <Route path="/organizations/:slug" element={<LegacyOrgRedirect />} />
                <Route path="/events" element={<EventsFeed />} />
                <Route path="/events/:id" element={<EventDetailView />} />
                <Route path="/events/:id/check-in" element={<StudentCheckIn />} />
                <Route path="/events/:id/check-in/present" element={<PresentCheckIn />} />
                <Route path="/events/:id/poster" element={<EventPoster />} />
                <Route path="/me" element={<MyInvolvementView />} />
                <Route path="/me/settings" element={<MySettingsView />} />
                <Route path="/me/record" element={<StudentRecordPage />} />

                {/* LTI Deep Linking picker, opened in a new top-level window from the LMS */}
                <Route path="/deep-link/:sessionId" element={<DeepLinkPicker />} />

                {/* Course-Context Routes */}
                <Route path="/c/:contextId">
                  <Route index element={<CourseContextHome />} />
                  <Route path="clubs/:slug" element={<ClubProfileView />} />
                  <Route path="clubs/:slug/reports" element={<ClubReportsPage />} />
                  <Route path="organizations" element={<Navigate to="" replace />} />
                  <Route path="organizations/:slug" element={<LegacyOrgRedirect />} />
                  <Route path="events" element={<EventsFeed />} />
                  <Route path="events/:id" element={<EventDetailView />} />
                  <Route path="events/:id/check-in" element={<StudentCheckIn />} />
                  <Route path="events/:id/check-in/present" element={<PresentCheckIn />} />
                  <Route path="me" element={<MyInvolvementView />} />
                  <Route path="me/settings" element={<MySettingsView />} />
                  <Route path="me/record" element={<StudentRecordPage />} />
                  <Route path="*" element={<NotFoundPage />} />
                </Route>

                {/* 404 Catch-All */}
                <Route path="*" element={<NotFoundPage />} />
              </Route>
            </Routes>
          </BrowserRouter>
        </QueryClientProvider>
      </MotionConfig>
    </ErrorBoundary>
  );
}
