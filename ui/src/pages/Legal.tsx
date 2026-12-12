import { useState, useEffect } from "react";
import { Link } from "react-router-dom";
import { apiFetch } from "../lib/api";

interface LegalMeta {
  page: string;
  title: string;
  desc: string;
  contact?: string;
  site?: string;
  name?: string;
  law?: string;
}

interface LegalProps {
  page: "privacy" | "terms" | "acceptable-use" | string;
}

export default function Legal({ page }: LegalProps) {
  const [state, setState] = useState<{
    resolvedPage: string;
    meta: LegalMeta | null;
    error: string;
  }>({
    resolvedPage: "",
    meta: null,
    error: "",
  });

  useEffect(() => {
    let active = true;

    apiFetch<LegalMeta>(`/api/legal/${encodeURIComponent(page)}`)
      .then((data) => {
        if (active) {
          setState({ resolvedPage: page, meta: data, error: "" });
        }
      })
      .catch((err: unknown) => {
        if (active) {
          setState({
            resolvedPage: page,
            meta: null,
            error:
              err instanceof Error ? err.message : "Failed to load legal page",
          });
        }
      });

    return () => {
      active = false;
    };
  }, [page]);

  const loading = state.resolvedPage !== page;
  const { meta, error } = state;

  if (loading) {
    return (
      <div className="min-h-screen bg-bg flex items-center justify-center p-4">
        <div className="w-full max-w-3xl animate-pulse space-y-4">
          <div className="h-8 bg-surface rounded w-3/4" />
          <div className="h-4 bg-surface rounded w-full" />
          <div className="h-4 bg-surface rounded w-5/6" />
          <div className="h-4 bg-surface rounded w-1/2" />
        </div>
      </div>
    );
  }

  if (error) {
    return (
      <div className="min-h-screen bg-bg flex items-center justify-center p-4">
        <div className="w-full max-w-3xl bg-surface-2 rounded-xl border border-line p-8 space-y-4">
          <h2 className="text-2xl font-bold text-danger">Error</h2>
          <p className="text-fg-secondary">{error}</p>
          <Link
            to="/"
            className="inline-block text-sm text-primary-400 hover:underline"
          >
            ← Back to ClipGrid
          </Link>
        </div>
      </div>
    );
  }

  if (!meta) return null;

  const orgName = meta.name || "ClipGrid";
  const siteUrl = meta.site || window.location.origin;
  const governingLaw = meta.law || "applicable local law";

  return (
    <div className="min-h-screen bg-surface-2 py-12 px-4">
      <div className="max-w-3xl mx-auto">
        <article className="bg-surface rounded-xl border border-line p-8 md:p-12">
          <header className="mb-8">
            <h1 className="text-3xl md:text-4xl font-bold text-fg mb-4">
              {meta.title}
            </h1>
            <p className="text-lg text-fg-secondary">{meta.desc}</p>
          </header>

          <div className="max-w-none text-fg-secondary space-y-6 leading-relaxed">
            <p>
              This policy applies to{" "}
              <strong className="text-fg">{orgName}</strong> ({siteUrl}).
              {meta.contact ? ` For questions, contact ${meta.contact}.` : ""}
            </p>
            <p>This agreement is governed by {governingLaw}.</p>
          </div>

          <footer className="mt-10 pt-8 border-t border-line text-sm text-fg-secondary flex flex-wrap items-center justify-between gap-4">
            <Link to="/" className="text-primary-400 hover:underline">
              ← Back to ClipGrid
            </Link>
            <div className="flex items-center gap-4">
              <Link to="/privacy" className="hover:text-fg">
                Privacy
              </Link>
              <Link to="/terms" className="hover:text-fg">
                Terms
              </Link>
              <Link to="/acceptable-use" className="hover:text-fg">
                Acceptable Use
              </Link>
            </div>
          </footer>
        </article>
      </div>
    </div>
  );
}
