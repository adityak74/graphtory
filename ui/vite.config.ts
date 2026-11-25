import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [react()],
  // the built board is served by `graphtory ui` from the Python package
  build: { outDir: "../src/graphtory/ui_dist", emptyOutDir: true },
  server: { proxy: { "/api": "http://127.0.0.1:7802" } }, // `npm run dev` next to `graphtory ui`
  test: { environment: "node" },
});
