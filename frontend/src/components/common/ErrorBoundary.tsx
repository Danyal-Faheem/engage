/**
 * Root error boundary with a recoverable error screen.
 */

import { TriangleAlert } from "lucide-react";
import React, { type ErrorInfo, type ReactNode } from "react";
import { Button } from "./Button";

interface ErrorBoundaryProps {
  children: ReactNode;
}

interface ErrorBoundaryState {
  hasError: boolean;
  error: Error | null;
}

/**
 * Catches JavaScript errors anywhere in the child component tree,
 * logs them, and displays a fallback UI with recovery actions.
 */
export class ErrorBoundary extends React.Component<ErrorBoundaryProps, ErrorBoundaryState> {
  constructor(props: ErrorBoundaryProps) {
    super(props);
    this.state = { hasError: false, error: null };
  }

  static getDerivedStateFromError(error: Error): ErrorBoundaryState {
    return { hasError: true, error };
  }

  componentDidCatch(error: Error, errorInfo: ErrorInfo): void {
    console.error("Uncaught error caught by ErrorBoundary:", error, errorInfo);
  }

  handleReset = (): void => {
    this.setState({ hasError: false, error: null });
  };

  handleReload = (): void => {
    window.location.reload();
  };

  render(): ReactNode {
    if (this.state.hasError) {
      return (
        <div className="min-h-screen bg-surface-subtle flex items-center justify-center p-4">
          <div className="w-full max-w-xl space-y-4 rounded-card border border-warning/30 bg-warning-bg p-6 text-warning-text">
            <div className="flex items-start gap-3">
              <TriangleAlert className="mt-1 size-5 shrink-0" aria-hidden="true" />
              <div className="min-w-0 space-y-1">
                <h1 className="text-title">Something went wrong</h1>
                <p className="text-body">
                  This page could not be shown. Try again, or reload the page. If it keeps
                  happening, tell your administrator.
                </p>
              </div>
            </div>
            {this.state.error?.message && (
              <p className="max-h-32 overflow-x-auto rounded-control bg-surface p-3 font-mono text-small text-text">
                {this.state.error.message}
              </p>
            )}
            <div className="flex flex-col gap-3 sm:flex-row">
              <Button variant="secondary" onClick={this.handleReset} className="w-full sm:w-auto">
                Try again
              </Button>
              <Button variant="primary" onClick={this.handleReload} className="w-full sm:w-auto">
                Reload page
              </Button>
            </div>
          </div>
        </div>
      );
    }

    return this.props.children;
  }
}
