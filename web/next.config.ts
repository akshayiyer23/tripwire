import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  agentRules: false, // AGENTS.md is kept by hand (see that file)
  cacheComponents: true,
  partialPrefetching: true,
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
