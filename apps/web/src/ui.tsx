import { useEffect, useRef, type ReactNode, type Ref } from "react";
import { Link } from "react-router-dom";
import { ApiError } from "./api";

export function Brand() {
  return (
    <span className="brand">
      <svg viewBox="0 0 32 32" aria-hidden="true">
        <rect x="3" y="3" width="10" height="10" rx="3" />
        <rect x="19" y="19" width="10" height="10" rx="3" />
        <path d="M13 8h6a5 5 0 0 1 5 5v6M8 13v6a5 5 0 0 0 5 5h6" />
      </svg>
      <span>
        Concept<b>Flow</b>
        <span className="brand-small">WORKSPACE</span>
      </span>
    </span>
  );
}

export function Status({ state }: { state: string }) {
  const label = state.toLowerCase().replaceAll("_", " ");
  const kind = ["READY", "SUCCEEDED"].includes(state)
    ? "success"
    : ["FAILED", "REJECTED", "EXPIRED", "NOT_ACCEPTED"].includes(state)
      ? "danger"
      : [
            "AWAITING_APPROVAL",
            "AWAITING_OPERATOR",
            "NEEDS_ATTENTION",
            "NEEDS_AUTH",
            "INDETERMINATE",
            "DELETING",
            "FENCED",
          ].includes(state)
        ? "warning"
        : [
              "RUNNING",
              "SCANNING",
              "SCAN_PENDING",
              "QUEUED",
              "CANCEL_REQUESTED",
              "ACCEPTED",
              "DISPATCHING",
            ].includes(state)
          ? "progress"
          : "neutral";
  return <span className={`status status-${kind}`}>{label}</span>;
}

export function MobileMenuToggle({
  expanded,
  onToggle,
  buttonRef,
}: {
  expanded: boolean;
  onToggle: () => void;
  buttonRef?: Ref<HTMLButtonElement>;
}) {
  return (
    <button
      ref={buttonRef}
      type="button"
      className="mobile-menu-toggle"
      aria-expanded={expanded}
      aria-controls="main-navigation"
      onClick={onToggle}
    >
      <svg viewBox="0 0 24 24" aria-hidden="true">
        <path
          d={expanded ? "M6 6l12 12M6 18 18 6" : "M4 6h16M4 12h16M4 18h16"}
        />
      </svg>
      {expanded ? "Close menu" : "Menu"}
    </button>
  );
}

export function SidebarToggle({
  expanded,
  onToggle,
}: {
  expanded: boolean;
  onToggle: () => void;
}) {
  return (
    <button
      type="button"
      className="button button-secondary sidebar-toggle"
      aria-expanded={expanded}
      aria-controls="workspace-sidebar"
      onClick={onToggle}
    >
      <svg viewBox="0 0 20 20" aria-hidden="true">
        <rect x="2.5" y="3.5" width="15" height="13" rx="2" />
        <path d="M7.5 3.5v13" />
      </svg>
      {expanded ? "Hide sidebar" : "Show sidebar"}
    </button>
  );
}

export function AppFooter() {
  return (
    <footer className="app-footer">
      <span>ConceptFlow · Saved versions. Clear outcomes.</span>
      <a href="/app/assets/THIRD_PARTY_NOTICES.txt">
        Third-party software licenses
      </a>
    </footer>
  );
}

export function Loading({
  label = "Loading your workspace…",
}: {
  label?: string;
}) {
  return (
    <div className="loading" role="status">
      <span className="spinner" aria-hidden="true" />
      {label}
    </div>
  );
}

export function ErrorNotice({
  error,
  onRetry,
}: {
  error: unknown;
  onRetry?: () => void;
}) {
  if (!error) return null;
  const message =
    error instanceof Error ? error.message : "Something went wrong. Try again.";
  return (
    <div className="notice notice-error" role="alert">
      <div>
        <strong>{message}</strong>
        {error instanceof ApiError && (
          <span className="error-code">
            {error.code.replaceAll("_", " ").toLowerCase()}
          </span>
        )}
        {error instanceof ApiError && error.issues.length > 0 && (
          <ul>
            {error.issues.slice(0, 8).map((issue, index) => (
              <li key={`${issue.code}-${index}`}>{issue.message}</li>
            ))}
          </ul>
        )}
      </div>
      <div className="notice-actions">
        {onRetry && (
          <button
            className="button button-small button-secondary"
            type="button"
            onClick={onRetry}
          >
            Try again
          </button>
        )}
        {error instanceof ApiError && error.status === 401 && (
          <a
            className="button button-small"
            href="/api/v1/auth/login?return_to=/app"
          >
            Sign in
          </a>
        )}
      </div>
    </div>
  );
}

export function Empty({
  title,
  children,
  action,
}: {
  title: string;
  children: ReactNode;
  action?: ReactNode;
}) {
  return (
    <div className="empty">
      <span className="empty-symbol" aria-hidden="true">
        <svg viewBox="0 0 40 40">
          <rect x="7" y="5" width="26" height="30" rx="5" />
          <path d="M13 14h14M13 20h14M13 26h9" />
        </svg>
      </span>
      <h2>{title}</h2>
      <p>{children}</p>
      {action}
    </div>
  );
}

export function PageHeading({
  eyebrow,
  title,
  children,
  action,
}: {
  eyebrow: string;
  title: string;
  children?: ReactNode;
  action?: ReactNode;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    heading.current?.focus({ preventScroll: true });
  }, []);
  return (
    <header className="page-heading">
      <div>
        <p className="eyebrow">{eyebrow}</p>
        <h1 ref={heading} tabIndex={-1}>
          {title}
        </h1>
        {children && <p className="page-description">{children}</p>}
      </div>
      {action}
    </header>
  );
}

export function WorkflowBack() {
  return (
    <Link className="text-link breadcrumb" to="/app/workflows">
      All workflows
    </Link>
  );
}
export function shortDate(value: string) {
  return new Intl.DateTimeFormat(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  }).format(new Date(value));
}
export function bytes(value: number) {
  return value >= 1048576
    ? `${(value / 1048576).toFixed(1)} MiB`
    : `${Math.ceil(value / 1024)} KiB`;
}
