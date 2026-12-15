/* Register a new account.

The form validates the password and guides the user through email verification.
 */

import { useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router-dom";
import { apiFetch } from "../lib/api";

export default function Signup() {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [name, setName] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [verifyEmail, setVerifyEmail] = useState(false);
  const navigate = useNavigate();

  const handleSubmit = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    setError("");
    if (password.length < 8) {
      setError("Password must be at least 8 characters.");
      return;
    }
    setLoading(true);
    try {
      const { user } = await apiFetch<{ user: { verified: boolean } }>(
        "/api/auth/signup",
        {
          method: "POST",
          body: JSON.stringify({
            email: email.trim(),
            password,
            name: name.trim(),
          }),
        },
      );
      if (user.verified === false) setVerifyEmail(true);
      else navigate("/app");
    } catch (err: unknown) {
      const message = err instanceof Error ? err.message : "Signup failed";
      setError(message);
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="min-h-screen bg-bg flex items-center justify-center p-4">
      <div className="w-full max-w-md card p-8">
        <h2 className="text-2xl font-bold text-fg mb-6 text-center">
          Create an account
        </h2>

        {verifyEmail ? (
          <div className="space-y-4">
            <p role="status">
              Check your email and follow the link to verify your account.
            </p>
            <Link className="btn-primary" to="/app">
              Continue to ClipGrid
            </Link>
          </div>
        ) : (
          <form onSubmit={handleSubmit} className="space-y-4">
            <div>
              <label
                htmlFor="email"
                className="block text-sm font-medium text-fg-secondary mb-1"
              >
                Email
              </label>
              <input
                id="email"
                type="email"
                required
                autoComplete="email"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                className="input"
              />
            </div>
            <div>
              <label
                htmlFor="name"
                className="block text-sm font-medium text-fg-secondary mb-1"
              >
                Name
              </label>
              <input
                id="name"
                type="text"
                required
                autoComplete="name"
                value={name}
                onChange={(e) => setName(e.target.value)}
                className="input"
              />
            </div>
            <div>
              <label
                htmlFor="password"
                className="block text-sm font-medium text-fg-secondary mb-1"
              >
                Password
              </label>
              <input
                id="password"
                type="password"
                required
                minLength={8}
                autoComplete="new-password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                className="input"
              />
            </div>

            {error && (
              <div
                className="notice error"
                role="alert"
                style={{ maxWidth: "none" }}
              >
                {error}
              </div>
            )}

            <button
              type="submit"
              disabled={loading}
              className="btn-primary w-full"
            >
              {loading ? "Creating account…" : "Create account"}
            </button>
          </form>
        )}

        <div className="mt-6 text-center text-sm text-fg-muted">
          Already have an account?{" "}
          <Link
            to="/login"
            className="text-primary-400 hover:underline font-medium"
          >
            Sign in
          </Link>
        </div>
      </div>
    </div>
  );
}
