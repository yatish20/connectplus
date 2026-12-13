"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { Brand, Card, ErrorNote, Field, GoodNote, PrimaryButton, Shell } from "@/components/ui";
import { api, friendlyError, hasSession, refreshSession, type Device, type User } from "@/lib/api";

type Mode = "signup" | "login" | "forgot";

export default function Home() {
  const [user, setUser] = useState<User | null>(null);
  const [booting, setBooting] = useState(true);

  const loadMe = useCallback(async () => {
    try {
      setUser(await api.me());
    } catch {
      setUser(null);
    }
  }, []);

  // Restore the session from the refresh cookie on first load.
  useEffect(() => {
    (async () => {
      if (hasSession() && (await refreshSession())) await loadMe();
      setBooting(false);
    })();
  }, [loadMe]);

  return (
    <Shell>
      {booting ? (
        <div className="size-10 animate-spin rounded-full border-2 border-line border-t-violet" />
      ) : user ? (
        <Profile user={user} onSignedOut={() => setUser(null)} />
      ) : (
        <AuthCard onAuthed={loadMe} />
      )}
    </Shell>
  );
}

function AuthCard({ onAuthed }: { onAuthed: () => Promise<void> }) {
  const [mode, setMode] = useState<Mode>("signup");
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  function switchTo(m: Mode) {
    setMode(m);
    setError(null);
    setNotice(null);
  }

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      if (mode === "forgot") {
        await api.forgotPassword(email);
        setNotice("If that email has an account, a reset link is on its way.");
        return;
      }
      if (mode === "signup") await api.register(email, password, name);
      else await api.login(email, password);
      await onAuthed();
    } catch (err) {
      setError(friendlyError(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="pop-in w-full max-w-sm">
      <Brand />
      <Card>
        {mode === "forgot" ? (
          <h2 className="mb-6 text-center font-display text-xl font-bold">Reset your password</h2>
        ) : (
          <div role="tablist" className="mb-6 grid grid-cols-2 rounded-full bg-raised p-1 text-sm font-semibold">
            {(["signup", "login"] as const).map((m) => (
              <button
                key={m}
                role="tab"
                aria-selected={mode === m}
                onClick={() => switchTo(m)}
                className={`rounded-full py-2 transition ${
                  mode === m ? "bg-text text-ink" : "text-muted hover:text-text"
                }`}
              >
                {m === "signup" ? "Sign up" : "Log in"}
              </button>
            ))}
          </div>
        )}

        <form onSubmit={submit} className="space-y-3">
          {mode === "signup" && (
            <Field label="What should friends call you?" value={name} onChange={setName} autoComplete="nickname" required maxLength={64} />
          )}
          <Field label="Email" type="email" value={email} onChange={setEmail} autoComplete="email" required />
          {mode !== "forgot" && (
            <Field
              label="Password"
              type="password"
              value={password}
              onChange={setPassword}
              autoComplete={mode === "signup" ? "new-password" : "current-password"}
              minLength={mode === "signup" ? 10 : 1}
              required
            />
          )}
          {mode === "signup" && <p className="px-1 text-xs text-muted">At least 10 characters.</p>}

          {error && <ErrorNote>{error}</ErrorNote>}
          {notice && <GoodNote>{notice}</GoodNote>}

          <PrimaryButton busy={busy}>
            {mode === "signup" ? "Create account" : mode === "login" ? "Let's go" : "Email me a link"}
          </PrimaryButton>
        </form>

        {mode === "login" && (
          <button onClick={() => switchTo("forgot")} className="mt-4 w-full text-center text-sm text-muted hover:text-text">
            Forgot password?
          </button>
        )}
        {mode === "forgot" && (
          <button onClick={() => switchTo("login")} className="mt-4 w-full text-center text-sm text-muted hover:text-text">
            Back to log in
          </button>
        )}
      </Card>
    </section>
  );
}

function VerifyBanner() {
  const [state, setState] = useState<"idle" | "sending" | "sent" | "error">("idle");
  return (
    <div className="mt-6 rounded-2xl border border-violet/40 bg-violet/10 px-4 py-3 text-sm">
      <p className="font-medium">Confirm your email</p>
      <p className="mt-0.5 text-muted">
        We sent you a link. Locally, every email lands in Mailpit (port 8025 by default).
      </p>
      <button
        disabled={state === "sending" || state === "sent"}
        onClick={async () => {
          setState("sending");
          try {
            await api.resendVerification();
            setState("sent");
          } catch {
            setState("error");
          }
        }}
        className="mt-2 font-semibold text-violet hover:underline disabled:opacity-60"
      >
        {state === "sent" ? "Sent. Check your inbox" : state === "error" ? "Couldn't send. Try again" : "Resend the link"}
      </button>
    </div>
  );
}

function Profile({ user, onSignedOut }: { user: User; onSignedOut: () => void }) {
  const [devices, setDevices] = useState<Device[]>([]);

  const load = useCallback(async () => {
    try {
      setDevices(await api.devices());
    } catch {
      onSignedOut();
    }
  }, [onSignedOut]);

  useEffect(() => {
    load();
  }, [load]);

  return (
    <section className="pop-in w-full max-w-md">
      <Card>
        <div className="flex items-center gap-4">
          <div className="grid size-16 place-items-center rounded-full bg-gradient-to-br from-violet to-coral font-display text-2xl font-black">
            {user.display_name.slice(0, 1).toUpperCase()}
          </div>
          <div className="min-w-0">
            <p className="text-sm text-muted">hey,</p>
            <h2 className="truncate font-display text-3xl font-extrabold tracking-tight">{user.display_name}</h2>
            <p className="truncate text-sm text-muted">
              {user.email}
              {user.email_verified_at && (
                <span className="ml-2 rounded-full bg-lime/20 px-2 py-0.5 text-[11px] font-bold text-lime">verified</span>
              )}
            </p>
          </div>
        </div>

        {!user.email_verified_at && <VerifyBanner />}

        <h3 className="mt-8 mb-3 text-xs font-semibold tracking-widest text-muted uppercase">Signed-in devices</h3>
        <ul className="space-y-2">
          {devices.map((d) => (
            <li key={d.id} className="flex items-center justify-between rounded-2xl bg-raised px-4 py-3">
              <div>
                <p className="font-medium">
                  {d.name}
                  {d.current && (
                    <span className="ml-2 rounded-full bg-lime px-2 py-0.5 text-[11px] font-bold text-ink">this one</span>
                  )}
                </p>
                <p className="text-xs text-muted">Active {new Date(d.last_seen_at).toLocaleString()}</p>
              </div>
              {!d.current && (
                <button
                  onClick={async () => {
                    await api.revokeDevice(d.id);
                    load();
                  }}
                  className="rounded-full px-3 py-1.5 text-sm font-semibold text-coral hover:bg-coral/10"
                >
                  Sign out
                </button>
              )}
            </li>
          ))}
        </ul>

        <button
          onClick={async () => {
            await api.logout();
            onSignedOut();
          }}
          className="mt-6 w-full rounded-full border border-line py-3 font-semibold transition hover:bg-raised"
        >
          Log out
        </button>
        <Link
          href="/chat"
          className="mt-8 block w-full rounded-full bg-violet py-3.5 text-center font-bold text-white transition hover:brightness-110"
        >
          Open chats
        </Link>
      </Card>
    </section>
  );
}
