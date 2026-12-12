// Small building blocks shared by every page.

export function Brand() {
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

export function Card({ children }: { children: React.ReactNode }) {
  return (
    <div className="rounded-[28px] border border-line bg-surface/80 p-6 backdrop-blur-xl">
      {children}
    </div>
  );
}

export function Field({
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

export function PrimaryButton({
  busy,
  children,
  ...rest
}: { busy?: boolean } & React.ButtonHTMLAttributes<HTMLButtonElement>) {
  return (
    <button
      {...rest}
      disabled={busy || rest.disabled}
      className="mt-2 w-full rounded-full bg-violet py-3.5 font-bold text-white transition hover:brightness-110 active:scale-[0.98] disabled:opacity-60"
    >
      {busy ? "One sec…" : children}
    </button>
  );
}

export function ErrorNote({ children }: { children: React.ReactNode }) {
  return (
    <p role="alert" className="rounded-2xl bg-coral/15 px-4 py-3 text-sm text-coral">
      {children}
    </p>
  );
}

export function GoodNote({ children }: { children: React.ReactNode }) {
  return (
    <p role="status" className="rounded-2xl bg-lime/15 px-4 py-3 text-sm text-lime">
      {children}
    </p>
  );
}

export function Shell({ children }: { children: React.ReactNode }) {
  return (
    <main className="grid min-h-dvh place-items-center px-5 py-10">
      <div className="aurora" aria-hidden />
      {children}
    </main>
  );
}
