import React from "react";

interface BadgeProps {
  variant?: "primary" | "secondary" | "danger" | "installed" | "downloading";
  className?: string;
  children: React.ReactNode;
}

export function Badge({
  variant = "primary",
  className = "",
  children,
}: BadgeProps) {
  const variantStyles = {
    primary: "bg-primary-400 text-ink font-semibold text-xs px-2 py-0.5 rounded",
    secondary: "bg-(--surface) border border-line text-fg text-xs px-2 py-0.5 rounded",
    danger: "bg-danger/15 border border-danger/30 text-danger text-xs px-2 py-0.5 rounded",
    installed: "bg-bg border border-line text-fg text-sm rounded-lg px-3 py-1.5",
    downloading: "bg-bg border border-line text-fg-secondary text-sm rounded-lg px-3 py-1.5",
  };

  return (
    <span className={[variantStyles[variant], className].filter(Boolean).join(" ")}>
      {children}
    </span>
  );
}
