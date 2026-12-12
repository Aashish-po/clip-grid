import type { ReactNode } from "react";

export interface PageHeaderProps {
  title: string;
  subtitle?: string;
  actions?: ReactNode;
  /** @deprecated Use `actions` instead. */
  optionalAction?: ReactNode;
}

/** One header for every page: title + subtitle left, actions right. */
export function PageHeader({
  title,
  subtitle,
  actions,
  optionalAction,
}: PageHeaderProps) {
  const actionNode = actions ?? optionalAction;
  return (
    <header className="page-head">
      <div className="page-head-text">
        <h1 className="page-title">{title}</h1>
        {subtitle && <p className="page-sub">{subtitle}</p>}
      </div>
      {actionNode && <div className="page-head-actions">{actionNode}</div>}
    </header>
  );
}

export interface EmptyStateProps {
  icon?: ReactNode;
  title: string;
  children?: ReactNode;
  action?: ReactNode;
  /** @deprecated Use `children` instead. */
  subtitle?: string;
  /** @deprecated Pass a rendered button via `action` instead. */
  CTAText?: string;
  /** @deprecated Pass a rendered button via `action` instead. */
  onCTA?: () => void;
  className?: string;
}

/** Centered empty/zero state. Every list view should use this. */
export function EmptyState({
  icon,
  title,
  children,
  action,
  subtitle,
  CTAText = "Try again",
  onCTA,
  className,
}: EmptyStateProps) {
  const body = children ?? subtitle;
  const actionNode =
    action ??
    (onCTA ? (
      <button type="button" className="btn-primary" onClick={onCTA}>
        {CTAText}
      </button>
    ) : null);
  return (
    <div className={["empty", className].filter(Boolean).join(" ")}>
      {icon && (
        <div className="empty-icon" aria-hidden="true">
          {icon}
        </div>
      )}
      <h3>{title}</h3>
      {body && <p>{body}</p>}
      {actionNode}
    </div>
  );
}
