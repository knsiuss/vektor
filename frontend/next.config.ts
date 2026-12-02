import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  reactStrictMode: true,
  // The native watcher misses writes made by other processes on this Windows setup,
  // which left the dev server serving stale code. Polling is the reliable fallback.
  watchOptions: { pollIntervalMs: 400 },
  async headers() {
    const baseHeaders = [
      { key: "X-Content-Type-Options", value: "nosniff" },
      { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
      { key: "Permissions-Policy", value: "camera=(), microphone=(), geolocation=()" },
    ];
    if (process.env.NODE_ENV === "development") {
      baseHeaders.push({ key: "Cache-Control", value: "no-store, must-revalidate" });
    }
    return [
      {
        source: "/:path*",
        headers: baseHeaders,
      },
      {
        // Prevent clickjacking on every app route except the embeddable public widget page.
        source: "/((?!embed/).*)",
        headers: [{ key: "X-Frame-Options", value: "DENY" }],
      },
    ];
  },
};

export default nextConfig;
