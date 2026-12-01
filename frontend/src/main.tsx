import React from "react";
import ReactDOM from "react-dom/client";
import App from "./App";
import "./index.css";
import { registerServiceWorker } from "./lib/pwa";
import { applyTheme, readInlinedTheme } from "./lib/theme";

// Apply the server-inlined institution colours before the first render, so nothing paints in the
// wrong colour.
const inlinedTheme = readInlinedTheme();
if (inlinedTheme) {
  applyTheme(inlinedTheme);
}

const rootElement = document.getElementById("root");

if (rootElement) {
  ReactDOM.createRoot(rootElement).render(
    <React.StrictMode>
      <App />
    </React.StrictMode>,
  );
}

// Production builds only: offline copies of the events and passes, and push alerts.
registerServiceWorker();
