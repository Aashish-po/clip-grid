import React from "react";

interface ButtonProps {
  type?: "button" | "submit" | "reset";
  variant?: "primary" | "secondary" | "danger" | "link";
  size?: "sm" | "md" | "lg";
  disabled?: boolean;
  loading?: boolean;
  className?: string;
  onClick?: () => void;
  children: React.ReactNode;
}

export function Button({
  type = "button",
  variant = "primary",
  size = "md",
  disabled = false,
  loading = false,
  className = "",
  onClick,
  children,
}: ButtonProps) {
  const baseClasses =
    "rounded-lg font-semibold transition-colors disabled:opacity-50 disabled:cursor-not-allowed";

  const variantClasses = {
    primary: "bg-primary-500 text-ink hover:bg-primary-hover",
    secondary:
      "bg-(--surface) border border-line text-fg hover:border-line-input",
    danger: "bg-danger text-white hover:bg-(--danger-hover)",
    link: "text-primary-400 underline decoration-line hover:text-primary-hover",
  };

  const sizeClasses = {
    sm: "px-3 py-1.5 text-xs",
    md: "px-6 py-3 text-sm",
    lg: "px-8 py-4 text-base",
  };

  return (
    <button
      type={type}
      disabled={disabled || loading}
      onClick={onClick}
      className={[
        baseClasses,
        variantClasses[variant],
        sizeClasses[size],
        className,
      ]
        .filter(Boolean)
        .join(" ")}
    >
      {loading ? (
        <span className="animate-pulse inline-block">Processing…</span>
      ) : (
        children
      )}
    </button>
  );
}
