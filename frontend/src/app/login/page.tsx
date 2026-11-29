"use client";

import React, { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { Lock, User, Eye, EyeOff } from "lucide-react";
import { motion, AnimatePresence, useReducedMotion } from "framer-motion";
import { setSession } from "@/lib/session";

// Demo accounts: emails only. The password is never shipped in the JavaScript bundle. For a presentation the deployment can opt in
// (DEMO_AUTOFILL=true) to serving it from GET /api/v1/auth/demo, and the Fill buttons then fill it too; otherwise they fill the email only.
const DEMO_ACCOUNTS = [
  { email: "rajivgandhi@pharmasense.in",        facility: "Rajiv Gandhi Govt. General Hospital", city: "Chennai, Tamil Nadu",     role: "State hospital · 2600 beds · quiet malaria district" },
  { email: "godda@pharmasense.in",              facility: "Sadar Hospital Godda",                city: "Godda, Jharkhand",        role: "District hospital · malaria surge (HIGH)" },
  { email: "budaun@pharmasense.in",             facility: "District Hospital Budaun",            city: "Budaun, Uttar Pradesh",   role: "District hospital · malaria surge (HIGH)" },
  { email: "chaibasa@pharmasense.in",           facility: "Sadar Hospital Chaibasa",             city: "West Singhbhum, Jharkhand", role: "District hospital · highest malaria burden" },
  { email: "kem.mumbai@pharmasense.in",         facility: "KEM Hospital",                        city: "Mumbai, Maharashtra",     role: "Municipal hospital · 1800 beds" },
  { email: "aiims.delhi@pharmasense.in",        facility: "AIIMS New Delhi",                     city: "New Delhi, Delhi",        role: "Tertiary referral · 2484 beds" },
  { email: "victoria.bangalore@pharmasense.in", facility: "Victoria Hospital",                   city: "Bengaluru, Karnataka",    role: "District hospital · 1260 beds" },
  { email: "pgimer.chandigarh@pharmasense.in",  facility: "PGIMER Chandigarh",                   city: "Chandigarh",              role: "Post-graduate institute · 2204 beds" },
];

export default function LoginPage() {
  const router = useRouter();
  const [email,       setEmail]       = useState("");
  const [password,    setPassword]    = useState("");
  const [showPass,    setShowPass]    = useState(false);
  const [error,       setError]       = useState("");
  const [showList,    setShowList]    = useState(false);          // the accounts column slides in after the first paint
  const [demoPass,    setDemoPass]    = useState("");             // only present when the deployment opted in to autofill
  const [filled,      setFilled]      = useState("");
  const [loading,     setLoading]     = useState(false);
  const reduce = useReducedMotion();

  useEffect(() => {
    const t = setTimeout(() => setShowList(true), reduce ? 0 : 450);
    fetch("/api/v1/auth/demo").then(r => (r.ok ? r.json() : null)).then(j => { if (j?.password) setDemoPass(j.password); }).catch(() => {});
    return () => clearTimeout(t);
  }, [reduce]);

  async function handleLogin(e: React.FormEvent) {
    e.preventDefault();
    setError("");
    setLoading(true);
    try {
      const res = await fetch("/api/v1/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email, password }),
      });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(body.detail || "Sign-in failed");
      setSession({ token: body.token, user: body.user });
      router.push("/overview/");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Sign-in failed");
      setLoading(false);
    }
  }

  function fillDemo(acc: typeof DEMO_ACCOUNTS[0]) {
    setEmail(acc.email);
    if (demoPass) setPassword(demoPass);
    setFilled(acc.email);
    setError("");
  }

  const spring = reduce ? { duration: 0 } : { type: "spring" as const, stiffness: 110, damping: 20, mass: 0.9 };

  return (
    <div className="min-h-screen flex items-center justify-center bg-[#f8f8f8] p-6">
      {/* The accounts column mounts after the first paint; `layout` makes the login card glide left to make room for it. */}
      <motion.div layout transition={spring} className="w-full max-w-5xl flex flex-col md:flex-row md:items-start md:justify-center gap-8 md:gap-12">

        {/* ───────────── Login ───────────── */}
        <motion.div layout transition={spring} className="w-full max-w-md shrink-0 mx-auto md:mx-0">
          <motion.div
            initial={{ opacity: 0, y: 10 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.35 }}
            className="bg-white border border-gray-200 rounded-2xl shadow-sm overflow-hidden"
          >
            <div className="p-8">
              <h1 className="text-2xl font-bold tracking-tight text-[#111111] mb-1">Login</h1>
              <p className="text-gray-500 text-sm mb-8">
                Sign in to access your facility&apos;s Pharmasense dashboard.
              </p>

              <form className="space-y-5" onSubmit={handleLogin}>
                <div className="space-y-1.5">
                  <label className="text-sm font-medium text-gray-700">Email</label>
                  <div className="relative">
                    <div className="absolute inset-y-0 left-0 pl-3 flex items-center pointer-events-none">
                      <User className="w-4 h-4 text-gray-400" />
                    </div>
                    <input
                      type="email"
                      value={email}
                      onChange={e => setEmail(e.target.value)}
                      required
                      className="w-full pl-10 pr-4 py-2.5 bg-gray-50 border border-gray-200 rounded-lg focus:outline-none focus:ring-2 focus:ring-black/10 focus:bg-white transition-all text-sm"
                      placeholder="you@pharmasense.in"
                    />
                  </div>
                </div>

                <div className="space-y-1.5">
                  <label className="text-sm font-medium text-gray-700">Password</label>
                  <div className="relative">
                    <div className="absolute inset-y-0 left-0 pl-3 flex items-center pointer-events-none">
                      <Lock className="w-4 h-4 text-gray-400" />
                    </div>
                    <input
                      type={showPass ? "text" : "password"}
                      value={password}
                      onChange={e => setPassword(e.target.value)}
                      required
                      className="w-full pl-10 pr-10 py-2.5 bg-gray-50 border border-gray-200 rounded-lg focus:outline-none focus:ring-2 focus:ring-black/10 focus:bg-white transition-all text-sm"
                      placeholder="••••••••"
                    />
                    <button
                      type="button"
                      onClick={() => setShowPass(p => !p)}
                      className="absolute inset-y-0 right-0 pr-3 flex items-center text-gray-400 hover:text-gray-600"
                    >
                      {showPass ? <EyeOff className="w-4 h-4" /> : <Eye className="w-4 h-4" />}
                    </button>
                  </div>
                </div>

                <AnimatePresence>
                  {error && (
                    <motion.div
                      initial={{ opacity: 0, height: 0 }}
                      animate={{ opacity: 1, height: "auto" }}
                      exit={{ opacity: 0, height: 0 }}
                      className="text-sm text-red-600 bg-red-50 border border-red-200 rounded-lg px-3 py-2"
                    >
                      {error}
                    </motion.div>
                  )}
                </AnimatePresence>

                <div className="pt-2">
                  <button
                    type="submit"
                    disabled={loading}
                    className="w-full py-3 bg-[#111111] text-white text-sm font-semibold hover:bg-black transition-colors flex items-center justify-center gap-2 rounded-lg disabled:opacity-60"
                  >
                    {loading ? (
                      <span className="w-4 h-4 border-2 border-white/30 border-t-white rounded-full animate-spin" />
                    ) : "Access Dashboard"}
                  </button>
                </div>
              </form>
            </div>
          </motion.div>

          <div className="text-center mt-10">
            <span className="text-2xl font-black tracking-tighter text-gray-400" style={{ letterSpacing: "-0.05em" }}>
              pharmasense
            </span>
            <div className="text-xs text-gray-400 mt-1">AI-Powered Pharmaceutical Supply Intelligence</div>
          </div>
        </motion.div>

        {/* ───────────── Demo facilities (right) ───────────── */}
        <AnimatePresence>
          {showList && (
            <motion.aside
              key="accounts"
              initial={{ opacity: 0, x: 70 }}
              animate={{ opacity: 1, x: 0 }}
              transition={spring}
              className="w-full max-w-md md:w-[26rem] shrink-0 mx-auto md:mx-0"
            >
              <div className="bg-white border border-gray-200 rounded-2xl shadow-sm p-4">
                <div className="px-2 pt-1 pb-3">
                  <div className="font-semibold text-gray-900 text-sm">Demo facilities</div>
                  <p className="text-xs text-gray-500 mt-0.5">
                    {demoPass
                      ? "Click a facility to fill its email and the shared demo password."
                      : "Click a facility to fill its email. All demo accounts share one password."}
                  </p>
                </div>
                <div className="space-y-2">
                  {DEMO_ACCOUNTS.map((acc, i) => (
                    <motion.button
                      type="button"
                      key={acc.email}
                      initial={{ opacity: 0, x: 24 }}
                      animate={{ opacity: 1, x: 0 }}
                      transition={reduce ? { duration: 0 } : { delay: 0.12 + i * 0.05, duration: 0.35, ease: "easeOut" }}
                      whileTap={reduce ? undefined : { scale: 0.985 }}
                      onClick={() => fillDemo(acc)}
                      className={`w-full text-left px-3 py-2.5 rounded-lg border transition-colors group ${
                        filled === acc.email && email === acc.email
                          ? "border-gray-900 bg-gray-50"
                          : "border-gray-200 hover:border-gray-900 hover:bg-gray-50"
                      }`}
                    >
                      <div className="flex items-start justify-between gap-2">
                        <div>
                          <div className="font-semibold text-gray-900 text-sm">{acc.facility}</div>
                          <div className="text-xs text-gray-500 mt-0.5">{acc.city} · {acc.role}</div>
                          <div className="text-[11px] text-gray-400 font-mono mt-1">{acc.email}</div>
                        </div>
                        <span className="text-[10px] font-bold text-gray-400 group-hover:text-gray-900 mt-1 shrink-0">
                          {filled === acc.email && email === acc.email ? "Filled ✓" : "Fill →"}
                        </span>
                      </div>
                    </motion.button>
                  ))}
                </div>
              </div>
            </motion.aside>
          )}
        </AnimatePresence>
      </motion.div>
    </div>
  );
}
