"use client";

import { useCallback, useEffect, useState } from "react";
import { api, friendlyError, hasSession, refreshSession, type Device, type User } from "@/lib/api";

type Mode = "signup" | "login";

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

  // Restore the session from a stored refresh token on first load.
  useEffect(() => {
    (async () => {
      if (hasSession() && (await refreshSession())) await loadMe();
      setBooting(false);
    })();
  }, [loadMe]);

  return (
    <main className="grid min-h-dvh place-items-center px-5 py-10">
      <div className="aurora" aria-hidden />
      {booting ? (
        <div className="size-10 animate-spin rounded-full border-2 border-line border-t-violet" />
      ) : user ? (
        <Profile user={user} onSignedOut={() => setUser(null)} />
      ) : (
        <AuthCard onAuthed={loadMe} />
      )}
    </main>
  );
}

function Brand() {
  return (
    <div className="mb-8 text-center">
      <div className="mx-auto mb-4 grid size-14 place-items-center rounded-[18px] bg-gradient-to-br from-violet via-coral to-lime text-2xl font-black text-ink shadow-[0_8px_40px_-8px_rgb(139_92_246/0.7)]">
        C+
      </div>
      <h1 className="font-display text-4xl font-extrabold tracking-tight">ConnectPlus</h1>
      <p className="mt-2 text-muted">your people. your space.</p>
    </div>
  );
}

function AuthCard({ onAuthed }: { onAuthed: () => Promise<void> }) {
  const [mode, setMode] = useState<Mode>("signup");
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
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
      <div className="rounded-[28px] border border-line bg-surface/80 p-6 backdrop-blur-xl">
        <div role="tablist" className="mb-6 grid grid-cols-2 rounded-full bg-raised p-1 text-sm font-semibold">
          {(["signup", "login"] as const).map((m) => (
            <button
              key={m}
              role="tab"
              aria-selected={mode === m}
              onClick={() => {
                setMode(m);
                setError(null);
              }}
              className={`rounded-full py-2 transition ${
                mode === m ? "bg-text text-ink" : "text-muted hover:text-text"
              }`}
            >
              {m === "signup" ? "Sign up" : "Log in"}
            </button>
          ))}
        </div>

        <form onSubmit={submit} className="space-y-3">
          {mode === "signup" && (
            <Field label="What should friends call you?" value={name} onChange={setName} autoComplete="nickname" required maxLength={64} />
          )}
          <Field label="Email" type="email" value={email} onChange={setEmail} autoComplete="email" required />
          <Field
            label="Password"
            type="password"
            value={password}
            onChange={setPassword}
            autoComplete={mode === "signup" ? "new-password" : "current-password"}
            minLength={mode === "signup" ? 10 : 1}
            required
          />
          {mode === "signup" && <p className="px-1 text-xs text-muted">At least 10 characters.</p>}

          {error && (
            <p role="alert" className="rounded-2xl bg-coral/15 px-4 py-3 text-sm text-coral">
              {error}
            </p>
          )}

          <button
            disabled={busy}
            className="mt-2 w-full rounded-full bg-violet py-3.5 font-bold text-white transition hover:brightness-110 active:scale-[0.98] disabled:opacity-60"
          >
            {busy ? "One sec…" : mode === "signup" ? "Create account" : "Let's go"}
          </button>
        </form>
      </div>
    </section>
  );
}

function Field({
  label,
  onChange,
  ...input
}: { label: string; onChange: (v: string) => void } & Omit<
  React.InputHTMLAttributes<HTMLInputElement>,
  "onChange"
>) {
  return (
    <label className="block">
      <span className="mb-1.5 block px-1 text-xs font-medium text-muted">{label}</span>
      <input
        {...input}
        onChange={(e) => onChange(e.target.value)}
        className="w-full rounded-2xl border border-line bg-raised px-4 py-3 text-text outline-none transition placeholder:text-muted focus:border-violet focus:ring-4 focus:ring-violet/20"
      />
    </label>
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
      <div className="rounded-[28px] border border-line bg-surface/80 p-6 backdrop-blur-xl">
        <div className="flex items-center gap-4">
          <div className="grid size-16 place-items-center rounded-full bg-gradient-to-br from-violet to-coral font-display text-2xl font-black">
            {user.display_name.slice(0, 1).toUpperCase()}
          </div>
          <div className="min-w-0">
            <p className="text-sm text-muted">hey,</p>
            <h2 className="truncate font-display text-3xl font-extrabold tracking-tight">{user.display_name}</h2>
            <p className="truncate text-sm text-muted">{user.email}</p>
          </div>
        </div>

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
      </div>
      <p className="mt-4 text-center text-sm text-muted">Chats arrive in Phase 1.</p>
    </section>
  );
}
