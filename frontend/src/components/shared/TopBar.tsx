"use client";

import { usePathname } from "next/navigation";
import { CalendarClock } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import useSWR from "swr";
import { fetcher, useSession } from "@/lib/session";

export function TopBar() {
  const pathname = usePathname() ?? "";
  const { user } = useSession();
  const { data: hosp } = useSWR(user ? `/api/v1/hospitals/${user.hospital_id}` : null, fetcher);
  const { data: fc } = useSWR(user ? `/api/v1/forecast/hospital/${user.hospital_id}` : null, fetcher);

  let title = "Overview";
  if (pathname.includes("inventory")) title = "Inventory Manager";
  else if (pathname.includes("orders")) title = "Purchase Orders";
  else if (pathname.includes("intelligence")) title = "Outbreak Intelligence";

  return (
    <div className="h-16 border-b border-border bg-white flex items-center justify-between px-8 sticky top-0 z-10 w-full">
      <h1 className="text-xl font-semibold tracking-tight">{title}</h1>
      <div className="flex items-center gap-6">
        {/* Honest freshness: the epidemiological data is a historical replay, not a live feed. */}
        <div className="flex items-center gap-2 text-sm text-muted-foreground" title="Latest week in the NVBDCP weekly malaria data this deployment holds">
          <CalendarClock className="w-4 h-4" />
          <span>Data as of {fc?.as_of ?? "…"} (replay)</span>
        </div>
        <Badge variant="secondary" className="font-medium">{hosp?.district_name ?? "…"}</Badge>
      </div>
    </div>
  );
}
