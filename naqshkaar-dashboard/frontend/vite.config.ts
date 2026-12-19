import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// `npm run dev` serves the UI on :5174 (Naqshkaar's app has 5173) and passes /api to the dashboard backend on :8100.
// `npm run build` writes dist/, which the backend serves itself (one address for everything).
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5174,
    strictPort: true, // a clear error instead of quietly taking another program's port
    proxy: { "/api": { target: "http://127.0.0.1:8100", changeOrigin: false } },
  },
  build: {
    outDir: "dist",
    chunkSizeWarningLimit: 1500, // three.js is large; this is a local tool, not a public website
  },
  test: { environment: "node" },
});
