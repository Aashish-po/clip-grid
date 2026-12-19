import { useEffect, useRef, useState } from "react";
import { NavLink, Outlet, useBlocker, useLocation } from "react-router-dom";
import {
  CalendarClock,
  ChevronDown,
  Inbox,
  LayoutDashboard,
  Library,
  Menu,
  MonitorPlay,
  Moon,
  Scissors,
  Settings,
  Sun,
  Telescope,
  HandCoins,
  Users,
} from "lucide-react";
import type { LucideIcon } from "lucide-react";
import { useTheme } from "../lib/use-theme";
import { apiFetch } from "../lib/api";
import PageBoundary from "./PageBoundary";
import Dialog from "./Dialog";
import { useEditorDirty } from "../lib/useUnsavedChanges";
import logoUrl from "../../public/logo-light.svg";
import logoDark from "../../public/logo.svg";

interface NavItem {
  to: string;
  label: string;
  icon: LucideIcon;
  end?: boolean;
}

// Routes are unchanged (/studio, /autopilot) so nothing else breaks;
// only the labels are user-facing.
const navGroups: { label: string; items: NavItem[] }[] = [
  {
    label: "Clip",
    items: [
      { to: "/app", label: "Dashboard", icon: LayoutDashboard, end: true },
      { to: "/app/inbox", label: "Inbox", icon: Inbox },
      { to: "/app/live-console", label: "Live Console", icon: MonitorPlay },
      { to: "/app/discover", label: "Live now", icon: Telescope },
      { to: "/app/library", label: "Library", icon: Library },
    ],
  },
  {
    label: "Earn",
    items: [{ to: "/app/campaigns", label: "Campaigns", icon: HandCoins }],
  },
  {
    label: "Produce",
    items: [
      { to: "/app/studio", label: "Editor & Styles", icon: Scissors },
      { to: "/app/scheduler", label: "Scheduler", icon: CalendarClock },
      { to: "/app/creators", label: "Creators", icon: Users },
    ],
  },
  {
    label: "System",
    items: [{ to: "/app/settings", label: "Settings", icon: Settings }],
  },
];

const titles = new Map(
  navGroups.flatMap((g) => g.items.map((i) => [i.to, i.label] as const)),
);

export default function Layout() {
  const { pathname } = useLocation();
  const { theme, setTheme } = useTheme();
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [menuOpen, setMenuOpen] = useState(false);
  const [features, setFeatures] = useState<{
    discover: boolean;
    campaigns: boolean;
  } | null>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const hasUnsavedChanges = useEditorDirty();
  const isMountRef = useRef(true);
  const blocker = useBlocker(({ currentLocation, nextLocation }) => {
    if (!hasUnsavedChanges || currentLocation.pathname !== "/app/studio") {
      return false;
    }
    if (currentLocation.pathname !== nextLocation.pathname) return true;
    const current = new URLSearchParams(currentLocation.search);
    const next = new URLSearchParams(nextLocation.search);
    return (
      current.get("job") !== next.get("job") ||
      current.get("clip") !== next.get("clip")
    );
  });
  const [account, setAccount] = useState<{
    label: string;
    admin: boolean;
  } | null>(null);
  const confirmDiscard = () => blocker.proceed?.();
  const keepEditing = () => blocker.reset?.();

  useEffect(() => {
    let active = true;
    apiFetch<{
      accounts: boolean;
      user: { is_admin: boolean; email: string; name: string };
      features?: { discover?: boolean; campaigns?: boolean };
    }>("/api/status")
      .then((status) => {
        if (active) {
          setAccount({
            label: status.accounts
              ? status.user.email || status.user.name
              : "Local",
            admin: status.user?.is_admin === true,
          });
          setFeatures({
            discover: status.features?.discover !== false,
            campaigns: status.features?.campaigns !== false,
          });
        }
      })
      .catch(() => {
        if (active) setFeatures({ discover: true, campaigns: true });
      });
    return () => {
      active = false;
    };
  }, []);

  const toggleTheme = () => setTheme(theme === "dark" ? "light" : "dark");

  // Per-route tab title.
  useEffect(() => {
    const key = pathname.replace(/\/$/, "") || "/app";
    const title = titles.get(key);
    document.title = title ? `${title} · Clip Grid` : "Clip Grid";
  }, [pathname]);

  // Close drawer and menu on navigation.
  useEffect(() => {
    if (isMountRef.current) {
      isMountRef.current = false;
      return;
    }
    setDrawerOpen(false);
    setMenuOpen(false);
  }, [pathname]);

  // Outside click + Escape close the account menu / mobile drawer.
  useEffect(() => {
    const onPointerDown = (e: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) {
        setMenuOpen(false);
      }
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setMenuOpen(false);
        setDrawerOpen(false);
      }
    };
    document.addEventListener("mousedown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, []);

  return (
    <div className="app">
      <a className="skip-link" href="#main-content">
        Skip to main content
      </a>
      <aside
        className={`sidebar${drawerOpen ? " open" : ""}`}
        aria-label="Primary"
      >
        <div className="sidebar-brand">
          {theme === "dark" ? (
            <img src={logoUrl} alt="Clip Grid" />
          ) : (
            <img src={logoDark} alt="Clip Grid" />
          )}
        </div>

        <nav className="nav">
          {navGroups.map((group) => {
            const items = group.items.filter((item) => {
              if (!features) return true;
              if (item.to === "/app/discover") return features.discover;
              if (item.to === "/app/campaigns") return features.campaigns;
              return true;
            });
            if (!items.length) return null;
            return (
              <div className="nav-group" key={group.label}>
                <span className="nav-group-label">{group.label}</span>
                {items.map(({ to, label, icon: Icon, end }) => (
                  <NavLink key={to} to={to} end={end} className="nav-link">
                    <Icon
                      size={18}
                      strokeWidth={1.75}
                      className="icon"
                      aria-hidden="true"
                    />
                    {label}
                  </NavLink>
                ))}
              </div>
            );
          })}
        </nav>

        <div className="sidebar-foot">
          <span className="status-dot" aria-hidden="true" />
          Local node
        </div>
      </aside>

      <button
        type="button"
        className={`scrim${drawerOpen ? " show" : ""}`}
        aria-label="Close navigation"
        onClick={() => setDrawerOpen(false)}
        tabIndex={drawerOpen ? 0 : -1}
      />

      <div className="main">
        <header className="topbar">
          <div className="topbar-left">
            <button
              type="button"
              className="menu-btn"
              aria-label="Open navigation"
              aria-expanded={drawerOpen}
              onClick={() => setDrawerOpen(true)}
            >
              <Menu size={18} aria-hidden="true" />
            </button>
          </div>

          <div className="topbar-actions">
            <button
              type="button"
              className="theme-btn"
              aria-label="Toggle theme"
              onClick={() => toggleTheme()}
            >
              <Sun size={18} aria-hidden="true" className="theme-icon sun" />
              <Moon size={18} aria-hidden="true" className="theme-icon moon" />
            </button>

            <div className="menu-wrap" ref={menuRef}>
              <button
                type="button"
                className="account-btn"
                aria-label="Account"
                aria-haspopup="menu"
                aria-expanded={menuOpen}
                onClick={() => setMenuOpen((v) => !v)}
              >
                <span className="avatar" aria-hidden="true">
                  {account?.label.charAt(0).toUpperCase() || "U"}
                </span>
                <span className="hide-sm">Account</span>
                <ChevronDown
                  size={16}
                  aria-hidden="true"
                  style={{
                    transform: menuOpen ? "rotate(180deg)" : undefined,
                    transition: "transform var(--ease)",
                  }}
                />
              </button>

              {menuOpen && (
                <div className="menu" role="menu">
                  <div className="menu-label">
                    {account
                      ? account.admin
                        ? "Administrator"
                        : "Member"
                      : "Workspace"}
                  </div>
                  <div
                    className="menu-item"
                    role="presentation"
                    style={{ overflowWrap: "anywhere", whiteSpace: "normal" }}
                  >
                    {account?.label || "Account"}
                  </div>
                  <hr className="divider" />
                  {account?.admin && (
                    <a className="menu-item" role="menuitem" href="/admin">
                      Admin
                    </a>
                  )}
                  <a
                    className="menu-item danger"
                    role="menuitem"
                    href="/logout"
                  >
                    Sign out
                  </a>
                </div>
              )}
            </div>
          </div>
        </header>

        <main id="main-content" className="content" tabIndex={-1}>
          <PageBoundary resetKey={pathname}>
            <Outlet />
          </PageBoundary>
        </main>
      </div>
      {blocker.state === "blocked" && (
        <Dialog
          title="Leave without saving?"
          description="Your clip or style edits have not been saved. Leave this workspace and lose those changes?"
          cancelLabel="Keep editing"
          confirmLabel="Discard changes"
          destructive
          onCancel={keepEditing}
          onConfirm={confirmDiscard}
        >
          <p>Save your changes before leaving if you want to keep them.</p>
        </Dialog>
      )}
    </div>
  );
}
