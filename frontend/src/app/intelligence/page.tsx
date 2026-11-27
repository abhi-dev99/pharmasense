"use client";

import { useState } from "react";
import useSWR from "swr";
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { Activity, Calendar, FlaskConical } from "lucide-react";
import { RiskPanel } from "@/components/dashboard/RiskPanel";
import { ModelEvidence } from "@/components/shared/ModelEvidence";
import { fetcher, useSession } from "@/lib/session";

type Tab = "risk" | "seasonal" | "model";
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const DISEASES = [
  { id: "malaria", label: "Malaria" }, { id: "dengue", label: "Dengue" },
  { id: "cholera", label: "Cholera" }, { id: "acute_diarrhoeal_disease", label: "Diarrhoeal" },
];

function Seasonal({ districtId }: { districtId: string }) {
  const [disease, setDisease] = useState("dengue");
  const { data } = useSWR(`/api/v1/forecast/seasonal/${districtId}?disease=${disease}`, fetcher);
  const rows = MONTHS.map((m, i) => ({ month: m, index: data?.months?.find((x: any) => x.month === i + 1)?.index ?? 0 }));
  return (
    <div className="space-y-4">
      <div className="flex gap-1 bg-gray-100 p-1 rounded-xl w-fit">
        {DISEASES.map(d => (
          <button key={d.id} onClick={() => setDisease(d.id)} className={`px-3 py-1.5 rounded-lg text-sm font-medium ${disease === d.id ? "bg-white shadow-sm text-gray-900" : "text-gray-500"}`}>{d.label}</button>
        ))}
      </div>
      <div className="bg-white border border-gray-200 rounded-xl p-4 shadow-sm">
        <div className="text-sm font-semibold text-gray-900">Typical seasonality in {data?.state ?? "…"}</div>
        <div className="text-xs text-gray-500 mb-3">1.0 = average month. {data?.basis}. This is a historical pattern, not a forecast.</div>
        <div className="h-64">
          <ResponsiveContainer width="100%" height="100%">
            <BarChart data={rows}><CartesianGrid strokeDasharray="3 3" stroke="#eee" /><XAxis dataKey="month" tick={{ fontSize: 11 }} /><YAxis tick={{ fontSize: 11 }} width={36} /><Tooltip />
              <Bar dataKey="index" fill="#111111" radius={[3, 3, 0, 0]} name="Seasonal index" /></BarChart>
          </ResponsiveContainer>
        </div>
      </div>
    </div>
  );
}

export default function IntelligencePage() {
  const [tab, setTab] = useState<Tab>("risk");
  const { user } = useSession();
  const { data: hosp } = useSWR(user ? `/api/v1/hospitals/${user.hospital_id}` : null, fetcher);
  const tabs = [
    { id: "risk" as Tab, label: "District Risk", icon: Activity },
    { id: "seasonal" as Tab, label: "Seasonality", icon: Calendar },
    { id: "model" as Tab, label: "Model Evidence", icon: FlaskConical },
  ];
  return (
    <div className="space-y-6 animate-in fade-in duration-500">
      <div className="flex gap-1 bg-gray-100 p-1 rounded-xl w-fit">
        {tabs.map(t => {
          const Icon = t.icon;
          return (
            <button key={t.id} onClick={() => setTab(t.id)} className={`flex items-center gap-2 px-4 py-2 rounded-lg text-sm font-medium transition-all ${tab === t.id ? "bg-white text-gray-900 shadow-sm" : "text-gray-500 hover:text-gray-700"}`}>
              <Icon className="w-4 h-4" />{t.label}
            </button>
          );
        })}
      </div>
      {tab === "risk" && hosp && <RiskPanel districtId={hosp.district_id} diseases="malaria,dengue,cholera,acute_diarrhoeal_disease" />}
      {tab === "seasonal" && hosp && <Seasonal districtId={hosp.district_id} />}
      {tab === "model" && <ModelEvidence />}
    </div>
  );
}
