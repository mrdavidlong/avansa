/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  experimental: {
    typedRoutes: true,
  },
  env: {
    NEXT_PUBLIC_API_BASE_URL:
      process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000",
  },
  async rewrites() {
    return {
      // frontoffice.avansa.ai is both the product's public pitch page and its
      // dashboard. The pitch page is a hand-written static HTML file in
      // public/, so the home page serves it as-is (no dashboard sidebar);
      // owners reach the dashboard through its "Sign in" link (/login).
      beforeFiles: [{ source: "/", destination: "/landing.html" }],
    };
  },
};

module.exports = nextConfig;
