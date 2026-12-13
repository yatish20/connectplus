"use client";

// Opened from the link in the reset email: /reset-password?token=...
import Link from "next/link";
import { useState } from "react";
import { Brand, Card, ErrorNote, Field, GoodNote, PrimaryButton, Shell } from "@/components/ui";
import { api, friendlyError, tokenFromUrl } from "@/lib/api";

export default function ResetPassword() {
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);
  const [busy, setBusy] = useState(false);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api.resetPassword(tokenFromUrl(), password);
      setDone(true);
    } catch (err) {
      setError(friendlyError(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Shell>
      <section className="pop-in w-full max-w-sm">
        <Brand />
        <Card>
          <h2 className="mb-6 text-center font-display text-xl font-bold">Choose a new password</h2>
          {done ? (
            <>
              <GoodNote>Password changed. For safety we signed you out on every device.</GoodNote>
              <Link href="/" className="mt-4 block text-center text-sm font-semibold text-violet hover:underline">
                Log in with your new password
              </Link>
            </>
          ) : (
            <form onSubmit={submit} className="space-y-3">
              <Field
                label="New password"
                type="password"
                value={password}
                onChange={setPassword}
                autoComplete="new-password"
                minLength={10}
                required
              />
              <p className="px-1 text-xs text-muted">At least 10 characters.</p>
              {error && <ErrorNote>{error}</ErrorNote>}
              <PrimaryButton busy={busy}>Save password</PrimaryButton>
            </form>
          )}
        </Card>
      </section>
    </Shell>
  );
}
