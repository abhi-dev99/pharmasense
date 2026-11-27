"use client";

import useSWR from "swr";
import { motion } from "framer-motion";
import { AlertTriangle, TrendingUp, Activity, Info } from "lucide-react";
import { fetcher } from "@/lib/session";

interface RiskScore {
  disease: string;
  score: number | null;
  risk_level: "HIGH" | "MEDIUM" | "LOW" | "UNKNOWN";
  predicted_cases: number;
  baseline_cases: number;
  model_used: string;
  is_anomaly: boolean;
  as_of?: string;
  horizon_weeks?: number;
  interval_80?: [number, number];
  observed_last_week?: number;
  basis?: string;
  note?: string;
}

interface RiskResponse {
  district_name: string;
  state: string;
  scores: RiskScore[];
  data_as_of: string | null;
}

const LEVEL = {
  HIGH:    { badge: "bg-red-100 text-red-700",       bar: "bg-red-500" },
  MEDIUM:  { badge: "bg-amber-100 text-amber-700",   bar: "bg-amber-500" },
  LOW:     { badge: "bg-emerald-100 text-emerald-700", bar: "bg-emerald-500" },
  UNKNOWN: { badge: "bg-gray-100 text-gray-600",     bar: "bg-gray-300" },
} as const;

const label = (d: string) => d.replace(/_/g, " ").replace(/\b\w/g, c => c.toUpperCase());

export function RiskPanel({ districtId, diseases = "malaria,dengue" }: { districtId: string; diseases?: string }) {
  const { data, error, isLoading } = useSWR<RiskResponse>(
    districtId ? `/api/v1/risk/district/${districtId}?diseases=${diseases}` : null,
    fetcher,
  );

  if (isLoading) {
    return <div className="grid grid-cols-1 md:grid-cols-3 gap-6 animate-pulse">{[1, 2, 3].map(i => <div key={i} className="h-48 bg-gray-100 rounded-xl" />)}</div>;
  }
  if (error || !data) {
    return <div className="p-6 bg-red-50 text-red-600 rounded-xl">Could not load risk for this district.</div>;
  }

  return (
    <div className="space-y-4">
      <div className="flex justify-between items-end">
        <div>
          <h2 className="text-2xl font-bold tracking-tight text-gray-900">Epidemiological Risk</h2>
          <p className="text-sm text-gray-500">{data.district_name}, {data.state}</p>
        </div>
        {data.data_as_of && <div className="text-xs text-gray-400">Data as of {data.data_as_of}</div>}
      </div>

      <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-6">
        {data.scores.map((s, idx) => {
          const c = LEVEL[s.risk_level] ?? LEVEL.UNKNOWN;
          const isForecast = s.model_used.startsWith("gradient_boosting");
          return (
            <motion.div key={s.disease} initial={{ opacity: 0, y: 12 }} animate={{ opacity: 1, y: 0 }} transition={{ delay: idx * 0.08 }}
              className="bg-white border border-gray-200 rounded-xl p-5 shadow-sm space-y-3">
              <div className="flex items-center justify-between">
                <h3 className="font-semibold text-gray-900">{label(s.disease)}</h3>
                <span className={`text-[10px] font-bold px-2 py-0.5 rounded-full ${c.badge}`}>{s.risk_level}</span>
              </div>

              {s.score !== null ? (
                <div>
                  <div className="flex justify-between text-xs text-gray-500 mb-1">
                    <span>{isForecast ? "Percentile vs this district's own history" : "Seasonal intensity this month"}</span>
                    <span className="font-semibold text-gray-800">{Math.round(s.score * 100)}{isForecast ? "th" : "%"}</span>
                  </div>
                  <div className="h-2 bg-gray-100 rounded-full overflow-hidden"><div className={`h-full ${c.bar}`} style={{ width: `${Math.round(s.score * 100)}%` }} /></div>
                </div>
              ) : (
                <p className="text-xs text-gray-500 flex gap-1.5"><Info className="w-3.5 h-3.5 shrink-0 mt-0.5" />{s.note ?? "No data"}</p>
              )}

              <div className="grid grid-cols-2 gap-3 text-sm">
                <div>
                  <div className="text-[11px] text-gray-400 flex items-center gap-1"><TrendingUp className="w-3 h-3" />{isForecast ? `Forecast, next ${s.horizon_weeks} wks` : "Typical per report"}</div>
                  <div className="font-bold text-gray-900">{s.predicted_cases.toLocaleString("en-IN")}</div>
                  {s.interval_80 && <div className="text-[10px] text-gray-400">80% range {s.interval_80[0]}–{s.interval_80[1]}</div>}
                </div>
                <div>
                  <div className="text-[11px] text-gray-400 flex items-center gap-1"><Activity className="w-3 h-3" />{isForecast ? "Recent average" : "Yearly average"}</div>
                  <div className="font-bold text-gray-900">{s.baseline_cases.toLocaleString("en-IN")}</div>
                </div>
              </div>

              {s.is_anomaly && <div className="text-xs text-red-600 flex items-center gap-1"><AlertTriangle className="w-3.5 h-3.5" />Last week was unusually high ({s.observed_last_week})</div>}
              <div className="text-[10px] font-mono text-gray-400 border-t border-gray-100 pt-2" title={s.basis}>
                {isForecast ? "Forecast · " : "Descriptive, not a forecast · "}{s.model_used}
              </div>
            </motion.div>
          );
        })}
      </div>
    </div>
  );
}
