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
  // The push service worker: always fetched fresh, and allowed to run only its own code.
  async headers() {
    return [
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
