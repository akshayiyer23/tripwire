import { fileURLToPath } from "node:url";

import { defineConfig } from "vitest/config";

// Unit and route tests run offline (no model, no network). The live agent eval is separate:
// `npm run eval:agent` (it calls Claude, so it costs money).
export default defineConfig({
  // server-only modules are fine to import in tests (it guards the browser bundle, not Node)
  resolve: { alias: { "@": fileURLToPath(new URL("./src", import.meta.url)), "server-only": fileURLToPath(new URL("./tests/server-only-stub.ts", import.meta.url)) } },
  test: { environment: "node", include: ["tests/**/*.test.ts"] },
});
