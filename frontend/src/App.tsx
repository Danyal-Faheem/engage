import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { motion } from "motion/react";
import { useState } from "react";
import { ClubDirectory } from "./components/clubs/ClubDirectory";
import { EventsFeed } from "./components/events/EventsFeed";
import { MyInvolvementView } from "./components/involvement/MyInvolvementView";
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

function EngageApp() {
  const [activeTab, setActiveTab] = useState<NavTab>("clubs");

  return (
    <div className="min-h-screen bg-stone-50 dark:bg-stone-950 text-stone-900 dark:text-stone-100 flex flex-col antialiased">
      {/* Top Application Shell Header */}
      <Header activeTab={activeTab} onTabChange={setActiveTab} />

      {/* Main Content Area: unobstructed bottom */}
      <main className="flex-1 max-w-7xl w-full mx-auto px-4 sm:px-6 lg:px-8 py-8 pb-16">
        <motion.div
          key={activeTab}
          initial={{ opacity: 0, y: 4 }}
          animate={{ opacity: 1, y: 0 }}
          transition={fluidSpring}
        >
          {activeTab === "clubs" && <ClubDirectory />}
          {activeTab === "events" && <EventsFeed />}
          {activeTab === "involvement" && <MyInvolvementView />}
        </motion.div>
      </main>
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
