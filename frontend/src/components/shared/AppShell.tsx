"use client";

import { useEffect } from "react";
import { usePathname, useRouter } from "next/navigation";
import { Sidebar } from "./Sidebar";
import { TopBar } from "./TopBar";
import { useSession } from "@/lib/session";

export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname() ?? "/";
  const router = useRouter();
  const { user, ready } = useSession();

  // Public routes: landing page and login. Everything else needs a session.
  const isPublic = pathname === "/" || pathname.startsWith("/login");

  useEffect(() => {
    if (ready && !user && !isPublic) router.replace("/login/");
  }, [ready, user, isPublic, router]);

  if (isPublic) return <>{children}</>;
  if (!ready || !user) return null;          // never flash private pages to a signed-out visitor

  return (
    <div className="flex min-h-screen bg-background">
      <Sidebar />
      <div className="flex-1 pl-60 flex flex-col">
        <TopBar />
        <main className="flex-1 p-8 overflow-auto">{children}</main>
      </div>
    </div>
  );
}
