import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  /* config options here */
  cacheComponents: true,
  // Off on purpose: with Partial Prefetching an unlisted dynamic path (an unknown paper id) is
  // answered with a 200 fallback shell before notFound() runs. Non-public papers must return a
  // real 404 (web-panel R15.3, R14.3), so unlisted paths render blocking instead.
  partialPrefetching: false,
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
};

export default nextConfig;
