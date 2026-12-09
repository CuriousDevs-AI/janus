import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  output: "standalone",
  allowedDevOrigins: ["127.0.0.1", "localhost"],
  // The development-only "N" indicator sat over the signed-in name at the bottom of the sidebar.
  // Production builds never show it.
  devIndicators: { position: "bottom-right" },
  // Old addresses, sent on before any page renders (a redirect() inside a page tripped a dev-only
  // "negative time stamp" error). Temporary, so they can be reused later.
  async redirects() {
    return [
      { source: "/memory", destination: "/ai?workspace=crm-sales", permanent: false },
      // The company's activity is its audit log, in Business Management.
      { source: "/activity", destination: "/audit?workspace=business", permanent: false },
      // Tickets live in the Support workspace; a ticket itself still opens at /tickets/:id.
      { source: "/tickets", destination: "/workspace/customer-support?view=tickets&workspace=customer-support", permanent: false },
      // Contacts are Customers now.
      { source: "/contacts", destination: "/customers", permanent: false },
      { source: "/contacts/:id", destination: "/customers/:id", permanent: false },
    ];
  },
  async headers() {
    return [
      // No page is framed by another site or sniffed into another type; HTTPS only once deployed.
      // A booking page (/b/…) is left frameable on purpose: companies put it on their own sites.
      {
        source: "/:path((?!b/).*)",
        headers: [
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "X-Frame-Options", value: "SAMEORIGIN" },
          ...(process.env.NODE_ENV === "production" ? [{ key: "Strict-Transport-Security", value: "max-age=63072000; includeSubDomains" }] : []),
        ],
      },
      // A header set here replaces the same header from a route handler, so the API bridge writes its
      // own policy: an uploaded file it passes on must keep "sandbox" (app/api/backend/[...path]).
      {
        source: "/:path((?!b/|api/backend/).*)",
        headers: [{ key: "Content-Security-Policy", value: "frame-ancestors 'self'" }],
      },
      // The push service worker: always fetched fresh, and allowed to run only its own code.
      {
        source: "/sw.js",
        headers: [
          { key: "Content-Type", value: "application/javascript; charset=utf-8" },
          { key: "Cache-Control", value: "no-cache, no-store, must-revalidate" },
          { key: "Content-Security-Policy", value: "default-src 'self'; script-src 'self'" },
        ],
      },
    ];
  },
};

export default nextConfig;
