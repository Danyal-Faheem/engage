/**
 * Root Error Boundary with Apple-styled recoverable error screen.
 */

import { AlertTriangle, RefreshCw, RotateCcw } from "lucide-react";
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
          <div className="max-w-md w-full bg-surface-raised rounded-3xl p-8 border border-border shadow-xl text-center space-y-6">
            <div className="w-16 h-16 rounded-2xl bg-warning-bg text-warning-text border border-warning/30 mx-auto flex items-center justify-center">
              <AlertTriangle className="w-8 h-8" />
            </div>

            <div className="space-y-2">
              <h1 className="text-xl sm:text-2xl font-extrabold text-text tracking-tight">
                Something went wrong
              </h1>
              <p className="text-sm text-muted">
                An unexpected error occurred while rendering this view. You can retry the operation
                or reload the application.
              </p>
              {this.state.error?.message && (
                <div className="p-3 rounded-xl bg-surface-subtle text-xs font-mono text-text text-left overflow-x-auto max-h-32">
                  {this.state.error.message}
                </div>
              )}
            </div>

            <div className="flex flex-col sm:flex-row items-center justify-center gap-3 pt-2">
              <Button variant="outline" onClick={this.handleReset} className="w-full sm:w-auto">
                <RotateCcw className="w-4 h-4 mr-1.5" />
                Try again
              </Button>
              <Button variant="primary" onClick={this.handleReload} className="w-full sm:w-auto">
                <RefreshCw className="w-4 h-4 mr-1.5" />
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
