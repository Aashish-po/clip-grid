import { Link } from "react-router-dom";

export default function Landing() {
  return (
    <div className="min-h-screen bg-bg text-fg">
      <header className="flex items-center justify-between px-6 py-4 max-w-6xl mx-auto">
        <Link to="/app" className="text-lg font-semibold">
          ClipGrid
        </Link>
        <div className="flex items-center gap-4 text-sm">
          <Link to="/login" className="text-fg-secondary hover:text-fg">
            Log in
          </Link>
          <Link
            to="/signup"
            className="px-4 py-2 rounded-lg bg-primary-400 hover:bg-primary-hover text-ink text-sm font-medium transition-colors"
          >
            Get started
          </Link>
        </div>
      </header>
      <main className="max-w-6xl mx-auto px-6 py-20 text-center">
        <h1 className="text-5xl md:text-6xl font-bold tracking-tight">
          Turn long videos into short clips
        </h1>
        <p className="mt-6 text-xl text-fg-secondary max-w-2xl mx-auto">
          ClipGrid finds the best moments from your long-form videos and live
          streams, picks clips with AI, and helps you post them everywhere.
        </p>
        <div className="mt-10 flex items-center justify-center gap-4">
          <Link
            to="/signup"
            className="px-6 py-3 rounded-lg bg-primary-400 hover:bg-primary-hover text-ink font-medium transition-colors"
          >
            Start clipping
          </Link>
          <Link
            to="/app"
            className="px-6 py-3 rounded-lg border border-line text-fg-secondary hover:text-fg transition-colors"
          >
            Open dashboard
          </Link>
        </div>
      </main>
    </div>
  );
}
