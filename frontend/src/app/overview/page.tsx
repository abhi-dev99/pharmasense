"use client";

import useSWR from "swr";
import { motion } from "framer-motion";
import { AlertTriangle, Activity, PackageOpen, CalendarClock } from "lucide-react";
import { RiskPanel } from "@/components/dashboard/RiskPanel";
import { OrderTable } from "@/components/dashboard/OrderTable";
import { AIBrief } from "@/components/dashboard/AIBrief";
import { fetcher, useSession } from "@/lib/session";

export default function OverviewPage() {
  const { user } = useSession();
  const hid = user?.hospital_id;
  const { data: forecast } = useSWR(hid ? `/api/v1/forecast/hospital/${hid}` : null, fetcher);
  const { data: hosp } = useSWR(hid ? `/api/v1/hospitals/${hid}` : null, fetcher);
  const { data: orders } = useSWR(hid ? `/api/v1/orders/hospital/${hid}` : null, fetcher);

  const recs: any[] = forecast?.orders ?? [];
  const critical = recs.filter(o => o.urgency === "HIGH").length;
  const pending = (orders?.orders ?? []).filter((o: any) => o.status === "DRAFT" || o.status === "PENDING_APPROVAL").length;
  const outlook = forecast?.outlook;

  const cards = [
    { label: "Critical Drug Alerts", value: critical, sub: `${recs.length} total recommendations`, icon: AlertTriangle, color: "text-red-500", loading: !forecast },
    { label: "Malaria Outlook (district)", value: outlook ? outlook.district_malaria_cases.toLocaleString("en-IN") : "…", sub: outlook ? `forecast cases, next ${outlook.horizon_weeks} wks · ${outlook.model}` : "", icon: Activity, color: "text-amber-500", loading: !forecast },
    { label: "Pending PO Approvals", value: pending, sub: pending > 0 ? "Action required" : "All clear", icon: PackageOpen, color: "text-indigo-500", loading: !orders },
    { label: "Data As Of", value: forecast?.as_of ?? "…", sub: "latest NVBDCP week held · historical replay", icon: CalendarClock, color: "text-emerald-600", loading: !forecast },
  ];

  return (
    <div className="space-y-8 animate-in fade-in duration-500">
      <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-4">
        {cards.map((card, i) => {
          const Icon = card.icon;
          return (
            <motion.div key={card.label} initial={{ opacity: 0, y: 12 }} animate={{ opacity: 1, y: 0 }} transition={{ delay: i * 0.08 }}
              className="bg-white border border-gray-200 rounded-xl p-5 shadow-sm">
              <div className="flex items-center justify-between mb-3">
                <span className="text-sm font-medium text-gray-600">{card.label}</span>
                <Icon className={`w-4 h-4 ${card.color}`} />
              </div>
              {card.loading ? <div className="h-8 w-16 bg-gray-100 rounded animate-pulse" /> : <div className={`text-3xl font-bold ${card.color}`}>{card.value}</div>}
              <p className="text-xs text-gray-400 mt-1">{card.sub}</p>
            </motion.div>
          );
        })}
      </div>

      {hid && <AIBrief hospitalId={hid} />}
      {hosp && <RiskPanel districtId={hosp.district_id} diseases="malaria,dengue,cholera,acute_diarrhoeal_disease" />}
      {hid && <OrderTable hospitalId={hid} />}

      {forecast?.assumptions && (
        <p className="text-[11px] text-gray-400 border-t border-gray-100 pt-4">
          Demo notes: stock levels are synthetic. Hospital share of district cases ({Math.round(forecast.assumptions.hospital_case_share * 100)}% for a {forecast.assumptions.tier.toLowerCase()} hospital),
          background consumption and equal weighting of P. vivax / P. falciparum protocols are assumptions. {forecast.assumptions.note}
        </p>
      )}
    </div>
  );
}
