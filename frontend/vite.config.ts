import path from "node:path";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

const BACKEND_PORT = process.env.ENGAGE_BACKEND_PORT || "8002";
const backendTarget = `http://127.0.0.1:${BACKEND_PORT}`;

// https://vite.dev/config/
export default defineConfig(({ mode }) => ({
  base: mode === "production" ? "/static/" : "/",
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: {
      "@": path.resolve(__dirname, "./src"),
    },
  },
  server: {
    port: 5173,
    // Fail instead of moving to 5174: Playwright waits on 5173 and would test whatever holds it.
    strictPort: true,
    proxy: {
      "/api": {
        target: backendTarget,
        changeOrigin: false,
      },
      "/auth": {
        target: backendTarget,
        changeOrigin: false,
      },
      "/lti": {
        target: backendTarget,
        changeOrigin: false,
      },
      "/unsubscribe": {
        target: backendTarget,
        changeOrigin: false,
      },
      // Served by Django outside the /api prefix; the e2e suite reads them through this server.
      "/manifest.webmanifest": {
        target: backendTarget,
        changeOrigin: false,
      },
      "/sw.js": {
        target: backendTarget,
        changeOrigin: false,
      },
      "/media": {
        target: backendTarget,
        changeOrigin: false,
      },
      "/fake_oauth": {
        target: backendTarget,
        changeOrigin: false,
      },
      "/fake_lms": {
        target: backendTarget,
        changeOrigin: false,
      },
      "/fake_canvas": {
        target: backendTarget,
        changeOrigin: false,
      },
      "/fake_sso": {
        target: backendTarget,
        changeOrigin: false,
      },
    },
  },
  build: {
    rollupOptions: {
      output: {
        manualChunks: {
          vendor: ["react", "react-dom"],
          motion: ["motion"],
          query: ["@tanstack/react-query"],
          icons: ["lucide-react"],
        },
      },
    },
  },
}));
