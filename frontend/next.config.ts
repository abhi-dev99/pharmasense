import type { NextConfig } from "next";

const dev = process.env.NODE_ENV === "development";
const BACKEND_URL = process.env.BACKEND_URL || "http://127.0.0.1:8000";

// Production: a static export (packaged into the API Lambda and served from the same origin, so /api/* needs no proxy).
// Development: `next dev` proxies /api/* to a locally running backend.
const nextConfig: NextConfig = dev
  ? { async rewrites() { return [{ source: "/api/:path*", destination: `${BACKEND_URL}/api/:path*` }]; } }
  : { output: "export", trailingSlash: true, images: { unoptimized: true } };

export default nextConfig;
