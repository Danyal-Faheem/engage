/**
 * Main application router and root provider setup for Engage.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MotionConfig } from "motion/react";
import {
  BrowserRouter,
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
import { CourseContextHome } from "./components/clubs/CourseContextHome";
import { ErrorBoundary } from "./components/common/ErrorBoundary";
import { NotFoundPage } from "./components/common/NotFoundPage";
import { DeepLinkPicker, FramedDeepLinkPicker } from "./components/deeplink/DeepLinkPicker";
import { EventDetailView } from "./components/events/EventDetailView";
import { EventsFeed } from "./components/events/EventsFeed";
import { MyInvolvementView } from "./components/involvement/MyInvolvementView";
import { CreateClubPage } from "./components/manage/CreateClubPage";
import { CreateEventPage } from "./components/manage/CreateEventPage";
import { RequireEventManager, RequireStaff } from "./components/manage/ManageGuards";
import { Header } from "./components/shell/Header";
import { CourseContext } from "./context/CourseContext";
import { useAuth } from "./hooks/useAuth";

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
 */
function AppShell() {
  const location = useLocation();
  const { user, isLoading } = useAuth();
  const match = location.pathname.match(/^\/c\/([^/]+)/);
  const contextId = match?.[1] ? decodeURIComponent(match[1]) : null;

  if (isLoading) {
    return <div aria-busy="true" className="min-h-screen bg-stone-50 dark:bg-stone-950" />;
  }
  if (!user) {
    const next = encodeURIComponent(location.pathname + location.search);
    return <Navigate to={`/login?next=${next}`} replace />;
  }

  return (
    <CourseContext.Provider value={contextId}>
      <div className="min-h-screen bg-stone-50 dark:bg-stone-950 text-stone-900 dark:text-stone-100 flex flex-col antialiased">
        <Header />
        <main className="flex-1 max-w-7xl w-full mx-auto px-4 sm:px-6 lg:px-8 py-8 pb-16">
          <Outlet />
        </main>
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
            <Routes>
              {/* Standalone Login Screen */}
              <Route path="/login" element={<LoginPage />} />

              {/* Framed LTI Deep Linking picker: token-scoped, no session, no app shell */}
              <Route path="/lti/deep-link/:token/picker" element={<FramedDeepLinkPicker />} />

              {/* Application Shell Routes */}
              <Route element={<AppShell />}>
                {/* Global Campus Directory & Events */}
                <Route path="/" element={<ClubDirectory />} />
                <Route path="/clubs/:slug" element={<ClubProfileView />} />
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
                <Route path="/organizations" element={<Navigate to="/" replace />} />
                <Route path="/organizations/:slug" element={<LegacyOrgRedirect />} />
                <Route path="/events" element={<EventsFeed />} />
                <Route path="/events/:id" element={<EventDetailView />} />
                <Route path="/me" element={<MyInvolvementView />} />

                {/* LTI Deep Linking picker, opened in a new top-level window from the LMS */}
                <Route path="/deep-link/:sessionId" element={<DeepLinkPicker />} />

                {/* Course-Context Routes */}
                <Route path="/c/:contextId">
                  <Route index element={<CourseContextHome />} />
                  <Route path="clubs/:slug" element={<ClubProfileView />} />
                  <Route path="organizations" element={<Navigate to="" replace />} />
                  <Route path="organizations/:slug" element={<LegacyOrgRedirect />} />
                  <Route path="events" element={<EventsFeed />} />
                  <Route path="events/:id" element={<EventDetailView />} />
                  <Route path="me" element={<MyInvolvementView />} />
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
