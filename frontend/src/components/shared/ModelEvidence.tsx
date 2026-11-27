"use client";

import useSWR from "swr";
import { CartesianGrid, Legend, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { fetcher } from "@/lib/session";

type Metrics = { mae: number; rmse: number; r2: number };
type Horizon = {
  n_test: number;
  served: Metrics;
  ridge: Metrics;
  naive_last_week: Metrics;
  seasonal_naive: Metrics;
  mean_last_4w: Metrics;
  event_served: { f1: number; precision: number; recall: number; accuracy: number; tp: number; fp: number; fn: number; tn: number };
  event_ridge: { f1: number };
  event_naive: { f1: number };
  interval_80_coverage: number;
};
type Evaluation = {
  version: string; model_type: string; trained_at: string; target: string; features: string[];
  hyperparameters: Record<string, number>;
  data: { districts: number; rows: number; train_end: string; test_window: [string, string]; source: string };
  feature_importance_h1: Record<string, number>;
  ridge_coefficients_h1: Record<string, number>;
  metrics: Record<string, Horizon>;
  backtest_h1_national: { week: string; actual: number; predicted: number; ridge: number }[];
  limitations: string[];
  exploratory?: { climate_regression?: { n_train: number; n_test: number; split: string; note: string; models: Record<string, { r2_test: number; mae_test_cases: number }> } };
};

const pct = (x: number) => `${Math.round(x * 100)}%`;

export function ModelEvidence({ compact = false }: { compact?: boolean }) {
  const { data, error } = useSWR<Evaluation>("/api/v1/model/evaluation", fetcher);
  if (error) return <div className="text-sm text-gray-500">Model evaluation is unavailable right now.</div>;
  if (!data) return <div className="h-64 bg-gray-50 rounded-xl animate-pulse" />;

  const h1 = data.metrics["1"], h4 = data.metrics["4"];
  const tiles = [
    { k: "1-week-ahead error", v: h1.served.mae.toFixed(2), sub: `cases/week MAE · linear ${h1.ridge.mae.toFixed(2)} · persistence ${h1.naive_last_week.mae.toFixed(2)}` },
    { k: "4-weeks-ahead error", v: h4.served.mae.toFixed(2), sub: `cases/week MAE · linear ${h4.ridge.mae.toFixed(2)} · persistence ${h4.naive_last_week.mae.toFixed(2)} (${pct(1 - h4.served.mae / h4.naive_last_week.mae)} lower)` },
    { k: "High-outbreak weeks, F1", v: h1.event_served.f1.toFixed(2), sub: `precision ${h1.event_served.precision.toFixed(2)} · recall ${h1.event_served.recall.toFixed(2)} · linear ${h1.event_ridge.f1.toFixed(2)} · persistence ${h1.event_naive.f1.toFixed(2)}` },
    { k: "80% interval coverage", v: pct(h1.interval_80_coverage), sub: "share of held-out weeks inside the stated range" },
  ];
  const coefs = Object.entries(data.feature_importance_h1).sort((a, b) => b[1] - a[1]);
  const maxC = Math.max(...coefs.map(([, v]) => v), 1e-9);

  return (
    <div className="space-y-6">
      <p className="text-sm text-gray-500">
        <span className="font-mono text-gray-700">{data.version}</span> · {data.data.districts} districts · {data.data.rows.toLocaleString("en-IN")} district-weeks ·
        trained on data to {data.data.train_end}, evaluated on <strong>held-out {data.data.test_window[0]} → {data.data.test_window[1]}</strong>
        ({h1.n_test.toLocaleString("en-IN")} predictions per horizon).
      </p>

      <div className="grid sm:grid-cols-2 lg:grid-cols-4 gap-4">
        {tiles.map(t => (
          <div key={t.k} className="bg-white border border-gray-200 rounded-xl p-4 shadow-sm">
            <div className="text-xs text-gray-500">{t.k}</div>
            <div className="text-3xl font-bold text-gray-900 my-1">{t.v}</div>
            <div className="text-[11px] text-gray-400 leading-snug">{t.sub}</div>
          </div>
        ))}
      </div>

      <div className="bg-white border border-gray-200 rounded-xl p-4 shadow-sm">
        <div className="text-sm font-semibold text-gray-900">National weekly malaria cases: actual vs 1-week-ahead forecast</div>
        <div className="text-xs text-gray-500 mb-3">Held-out test period; every point is a forecast made one week earlier, summed over {data.data.districts} districts.</div>
        <div className="h-64">
          <ResponsiveContainer width="100%" height="100%">
            <LineChart data={data.backtest_h1_national} margin={{ top: 5, right: 12, left: 0, bottom: 0 }}>
              <CartesianGrid strokeDasharray="3 3" stroke="#eee" />
              <XAxis dataKey="week" tick={{ fontSize: 10 }} minTickGap={40} />
              <YAxis tick={{ fontSize: 10 }} width={52} />
              <Tooltip />
              <Legend wrapperStyle={{ fontSize: 12 }} />
              <Line type="monotone" dataKey="actual" stroke="#111111" dot={false} strokeWidth={2} name="Actual" />
              <Line type="monotone" dataKey="ridge" stroke="#a5b4fc" dot={false} strokeWidth={1.5} strokeDasharray="4 3" name="Linear baseline" />
              <Line type="monotone" dataKey="predicted" stroke="#ef4444" dot={false} strokeWidth={2} name="Gradient boosting (1 wk ahead)" />
            </LineChart>
          </ResponsiveContainer>
        </div>
      </div>

      {!compact && (
        <div className="grid lg:grid-cols-2 gap-6">
          <div className="bg-white border border-gray-200 rounded-xl p-4 shadow-sm">
            <div className="text-sm font-semibold text-gray-900 mb-1">Test error by horizon (MAE, cases/week)</div>
            <table className="w-full text-xs mt-2">
              <thead><tr className="text-left text-gray-400"><th className="py-1">Weeks ahead</th><th>Boosting</th><th>Linear</th><th>Last week</th><th>Same week last yr</th><th>4-wk mean</th><th>R²</th></tr></thead>
              <tbody>
                {["1", "2", "3", "4"].map(h => {
                  const m = data.metrics[h];
                  return (
                    <tr key={h} className="border-t border-gray-100">
                      <td className="py-1.5">{h}</td><td className="font-semibold">{m.served.mae.toFixed(2)}</td><td>{m.ridge.mae.toFixed(2)}</td><td>{m.naive_last_week.mae.toFixed(2)}</td>
                      <td>{m.seasonal_naive.mae.toFixed(2)}</td><td>{m.mean_last_4w.mae.toFixed(2)}</td><td>{m.served.r2.toFixed(3)}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
            <p className="text-[11px] text-gray-400 mt-2">&quot;Same as last week&quot; is a strong baseline at one week; the gap widens with the horizon. The tree model beats the linear regression at every horizon.</p>
          </div>

          <div className="bg-white border border-gray-200 rounded-xl p-4 shadow-sm">
            <div className="text-sm font-semibold text-gray-900 mb-1">What the model uses (permutation importance, 1 week: error increase when a feature is scrambled)</div>
            <div className="space-y-1.5 mt-2">
              {coefs.map(([name, v]) => (
                <div key={name} className="flex items-center gap-2 text-xs">
                  <span className="w-20 font-mono text-gray-600">{name}</span>
                  <div className="flex-1 h-2 bg-gray-100 rounded-full overflow-hidden">
                    <div className="h-full bg-indigo-500" style={{ width: `${(Math.max(v, 0) / maxC) * 100}%` }} />
                  </div>
                  <span className="w-12 text-right text-gray-500">{v.toFixed(3)}</span>
                </div>
              ))}
            </div>
          </div>
        </div>
      )}

      {!compact && data.exploratory?.climate_regression && (
        <div className="bg-white border border-gray-200 rounded-xl p-4 shadow-sm">
          <div className="text-sm font-semibold text-gray-900 mb-1">A negative result: does climate explain outbreak size?</div>
          <div className="text-xs text-gray-500 mb-3">Multiple linear regression on EpiClim outbreak records ({data.exploratory.climate_regression.split}; {data.exploratory.climate_regression.n_test} test records). Test R² of three nested models:</div>
          <div className="grid sm:grid-cols-3 gap-3">
            {Object.entries(data.exploratory.climate_regression.models).map(([k, m]) => (
              <div key={k} className="rounded-lg bg-gray-50 p-3">
                <div className="text-[11px] text-gray-500">{k.replace(/_/g, " ")}</div>
                <div className="text-xl font-bold text-gray-900">{m.r2_test.toFixed(3)}</div>
              </div>
            ))}
          </div>
          <p className="text-xs text-gray-500 mt-3">{data.exploratory.climate_regression.note}</p>
        </div>
      )}

      <div className="bg-amber-50 border border-amber-200 rounded-xl p-4">
        <div className="text-sm font-semibold text-amber-900 mb-1">Limits, stated plainly</div>
        <ul className="text-xs text-amber-900/80 space-y-1 list-disc pl-4">{data.limitations.map(l => <li key={l}>{l}</li>)}</ul>
      </div>
    </div>
  );
}
