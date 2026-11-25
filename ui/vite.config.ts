import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import path from "node:path";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: { alias: { "@": path.resolve(__dirname, "src") } },
  // the built board is served by `graphtory ui` from the Python package
  build: { outDir: "../src/graphtory/ui_dist", emptyOutDir: true },
  server: { proxy: { "/api": "http://127.0.0.1:7802" } }, // `npm run dev` next to `graphtory ui`
  test: { environment: "node" },
});
