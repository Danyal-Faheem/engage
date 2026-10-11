import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { AnimatePresence, motion } from "motion/react";
import { useState } from "react";
import { ClubDirectory } from "./components/clubs/ClubDirectory";
import { EventsFeed } from "./components/events/EventsFeed";
import { MyInvolvementView } from "./components/involvement/MyInvolvementView";
import { DevPersonaSwitcher } from "./components/shell/DevPersonaSwitcher";
import { Header, type NavTab } from "./components/shell/Header";
import { fluidSpring } from "./lib/motion";

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      refetchOnWindowFocus: false,
      retry: 1,
    },
  },
});

const pageVariants = {
  initial: { opacity: 0, y: 8 },
  animate: { opacity: 1, y: 0, transition: fluidSpring },
  exit: { opacity: 0, y: -6, transition: { duration: 0.15, ease: "easeIn" as const } },
};

function EngageApp() {
  const [activeTab, setActiveTab] = useState<NavTab>("clubs");

  return (
    <div className="min-h-screen bg-stone-50 dark:bg-stone-950 text-stone-900 dark:text-stone-100 flex flex-col antialiased">
      {/* Top Application Shell Header */}
      <Header activeTab={activeTab} onTabChange={setActiveTab} />

      {/* Main Content Area */}
      <main className="flex-1 max-w-7xl w-full mx-auto px-4 sm:px-6 lg:px-8 py-8 pb-28">
        <AnimatePresence mode="wait">
          {activeTab === "clubs" && (
            <motion.div
              key="clubs"
              variants={pageVariants}
              initial="initial"
              animate="animate"
              exit="exit"
            >
              <ClubDirectory />
            </motion.div>
          )}

          {activeTab === "events" && (
            <motion.div
              key="events"
              variants={pageVariants}
              initial="initial"
              animate="animate"
              exit="exit"
            >
              <EventsFeed />
            </motion.div>
          )}

          {activeTab === "involvement" && (
            <motion.div
              key="involvement"
              variants={pageVariants}
              initial="initial"
              animate="animate"
              exit="exit"
            >
              <MyInvolvementView />
            </motion.div>
          )}
        </AnimatePresence>
      </main>

      {/* Floating Apple-Style Dev Persona Switcher */}
      <DevPersonaSwitcher />
    </div>
  );
}

export default function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <EngageApp />
    </QueryClientProvider>
  );
}
