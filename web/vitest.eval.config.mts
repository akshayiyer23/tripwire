import { fileURLToPath } from "node:url";

import { loadEnv } from "vite";
import { defineConfig } from "vitest/config";

// The live agent eval: real Claude calls against the published data. Costs money; run on purpose.
//   npm run eval:agent              run the 15 questions
//   EVAL_ESTIMATE=1 npm run eval:agent   only count tokens (free) and print the expected cost
export default defineConfig({
  resolve: { alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) } },
  test: {
    environment: "node",
    include: ["eval/**/*.eval.ts"],
    testTimeout: 120_000,
    fileParallelism: false,
    env: loadEnv("", process.cwd(), ""),
  },
});
