"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";
import { useAuth } from "@/components/AuthProvider";

export default function HomePage() {
  const { token, ready } = useAuth();
  const router = useRouter();

  useEffect(() => {
    if (!ready) return;
    router.replace(token ? "/chat" : "/login");
  }, [ready, token, router]);

  return (
    <div className="flex min-h-screen items-center justify-center bg-[var(--surface)] px-4">
      <p role="status" className="text-sm text-[var(--muted)]">
        Loading Twiggy Genie...
      </p>
    </div>
  );
}
