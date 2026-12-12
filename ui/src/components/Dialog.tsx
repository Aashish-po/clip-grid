import { useEffect, useRef, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { Button } from "./Button";

interface DialogProps {
  isOpen?: boolean;
  onClose?: () => void;
  onCancel?: () => void;
  onConfirm?: () => void;
  title: string;
  description?: string;
  children: ReactNode;
  size?: "sm" | "md" | "lg";
  cancelLabel?: string;
  confirmLabel?: string;
  destructive?: boolean;
  busy?: boolean;
  confirmDisabled?: boolean;
  closeOnEscape?: boolean;
  closeOnOverlayClick?: boolean;
}

const focusableSelectors = [
  "a[href]",
  "button:not([disabled])",
  "textarea:not([disabled])",
  "input:not([disabled])",
  "select:not([disabled])",
  "[tabindex]:not([tabindex='-1'])",
].join(", ");

function getFocusableElements(container: HTMLElement): HTMLElement[] {
  return Array.from(
    container.querySelectorAll<HTMLElement>(focusableSelectors),
  ).filter((el) => el.offsetWidth > 0 || el.offsetHeight > 0);
}

export function Dialog(props: DialogProps) {
  const {
    isOpen = true,
    onClose,
    onCancel,
    onConfirm,
    title,
    description,
    children,
    size = "md",
    cancelLabel,
    confirmLabel,
    destructive = false,
    busy = false,
    confirmDisabled = false,
    closeOnEscape = true,
    closeOnOverlayClick = true,
  } = props;
  const dismiss = onClose ?? onCancel;
  const dialogRef = useRef<HTMLDivElement>(null);
  const previousActiveElement = useRef<HTMLElement | null>(null);
  const latestRef = useRef({ dismiss, closeOnEscape, busy });

  useEffect(() => {
    latestRef.current = { dismiss, closeOnEscape, busy };
  });

  useEffect(() => {
    if (!isOpen) return;

    previousActiveElement.current = document.activeElement as HTMLElement;

    const handleKeyDown = (e: KeyboardEvent) => {
      const state = latestRef.current;
      if (e.key === "Escape" && state.closeOnEscape) {
        e.preventDefault();
        if (!state.busy) state.dismiss?.();
        return;
      }

      if (e.key === "Tab" && dialogRef.current) {
        const focusable = getFocusableElements(dialogRef.current);
        if (focusable.length === 0) return;
        const first = focusable[0];
        const last = focusable[focusable.length - 1];

        if (e.shiftKey && document.activeElement === first) {
          e.preventDefault();
          last.focus();
        } else if (!e.shiftKey && document.activeElement === last) {
          e.preventDefault();
          first.focus();
        }
      }
    };

    document.addEventListener("keydown", handleKeyDown);
    document.body.style.overflow = "hidden";

    const frame = requestAnimationFrame(() => {
      if (dialogRef.current) {
        const firstFocusable = getFocusableElements(dialogRef.current)[0];
        firstFocusable?.focus();
      }
    });

    return () => {
      cancelAnimationFrame(frame);
      document.removeEventListener("keydown", handleKeyDown);
      document.body.style.overflow = "";
      previousActiveElement.current?.focus();
    };
  }, [isOpen]);

  if (!dismiss) {
    throw new Error("Dialog requires an onClose or onCancel handler.");
  }

  if (!isOpen) return null;

  const sizeClasses = {
    sm: "max-w-md",
    md: "max-w-lg",
    lg: "max-w-2xl",
  };

  const dialogContent = (
    <div
      className="fixed inset-0 z-60 flex items-center justify-center p-4"
      role="dialog"
      aria-modal="true"
      aria-labelledby={title ? "dialog-title" : undefined}
      aria-describedby={description ? "dialog-description" : undefined}
    >
      <div
        className="fixed inset-0 bg-black/70 backdrop-blur-sm transition-opacity z-50"
        aria-hidden="true"
        onClick={closeOnOverlayClick && !busy ? dismiss : undefined}
      />
      <div
        ref={dialogRef}
        className={`w-full ${sizeClasses[size]} bg-surface-1 border border-line ring-1 ring-white/5 rounded-xl shadow-2xl overflow-hidden z-70`}
      >
        <div className="flex items-start justify-between p-4 border-b border-line">
          <div className="flex-1 pr-4">
            <h2 id="dialog-title" className="text-lg font-semibold text-fg">
              {title}
            </h2>
            {description && (
              <p id="dialog-description" className="mt-1 text-sm text-fg-muted">
                {description}
              </p>
            )}
          </div>
          <button
            type="button"
            className="shrink-0 p-1 text-fg-muted hover:text-fg rounded-md hover:bg-surface-2 transition-colors focus:outline-none focus:ring-2 focus:ring-primary-500"
            onClick={dismiss}
            disabled={busy}
            aria-label="Close dialog"
          >
            <svg
              width="20"
              height="20"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              aria-hidden="true"
            >
              <path d="M18 6L6 18M6 6l12 12" />
            </svg>
          </button>
        </div>
        <div className="p-4">{children}</div>
        {(cancelLabel || confirmLabel || onConfirm) && (
          <div className="flex justify-end gap-3 border-t border-line p-4">
            <Button variant="secondary" onClick={dismiss} disabled={busy}>
              {cancelLabel ?? "Cancel"}
            </Button>
            {onConfirm && (
              <Button
                variant={destructive ? "danger" : "primary"}
                onClick={onConfirm}
                loading={busy}
                disabled={busy || confirmDisabled}
              >
                {confirmLabel ?? "Confirm"}
              </Button>
            )}
          </div>
        )}
      </div>
    </div>
  );

  return createPortal(dialogContent, document.body);
}

export default Dialog;

export interface AlertDialogProps {
  isOpen: boolean;
  onClose: () => void;
  onConfirm: () => void;
  title: string;
  description?: string;
  confirmText?: string;
  cancelText?: string;
  variant?: "danger" | "primary";
  confirmLoading?: boolean;
}

export function AlertDialog({
  isOpen,
  onClose,
  onConfirm,
  title,
  description,
  confirmText = "Confirm",
  cancelText = "Cancel",
  variant = "danger",
  confirmLoading = false,
}: AlertDialogProps) {
  const handleConfirm = () => {
    onConfirm();
    if (!confirmLoading) onClose();
  };

  return (
    <Dialog
      isOpen={isOpen}
      onClose={onClose}
      title={title}
      description={description}
      size="sm"
    >
      <div className="flex flex-col gap-4">
        <div className="flex gap-3 justify-end">
          <Button
            variant="secondary"
            onClick={onClose}
            disabled={confirmLoading}
          >
            {cancelText}
          </Button>
          <Button
            variant={variant}
            onClick={handleConfirm}
            loading={confirmLoading}
            disabled={confirmLoading}
          >
            {confirmLoading ? "Confirming…" : confirmText}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}
