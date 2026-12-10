import { fileURLToPath } from "node:url";

import { defineConfig } from "vitest/config";

// Unit and route tests run offline (no model, no network). The live agent eval is separate:
// `npm run eval:agent` (it calls Claude, so it costs money).
export default defineConfig({
  resolve: { alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) } },
  test: { environment: "node", include: ["tests/**/*.test.ts"] },
});
