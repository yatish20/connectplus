"use client";

// Opened from the link in the verification email: /verify-email?token=...
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { Brand, Card, ErrorNote, GoodNote, Shell } from "@/components/ui";
import { api, friendlyError, tokenFromUrl } from "@/lib/api";

export default function VerifyEmail() {
  const [result, setResult] = useState<{ ok: boolean; text: string } | null>(null);
  const sent = useRef(false); // React dev mode runs effects twice; send once

  useEffect(() => {
    if (sent.current) return;
    sent.current = true;
    api
      .verifyEmail(tokenFromUrl())
      .then(() => setResult({ ok: true, text: "Email confirmed. You're all set." }))
      .catch((e) => setResult({ ok: false, text: friendlyError(e) }));
  }, []);

  return (
    <Shell>
      <section className="pop-in w-full max-w-sm">
        <Brand />
        <Card>
          {!result ? (
            <p className="text-center text-muted">Checking your link…</p>
          ) : result.ok ? (
            <GoodNote>{result.text}</GoodNote>
          ) : (
            <ErrorNote>{result.text}</ErrorNote>
          )}
          <Link href="/" className="mt-4 block text-center text-sm font-semibold text-violet hover:underline">
            Go to ConnectPlus
          </Link>
        </Card>
      </section>
    </Shell>
  );
}
