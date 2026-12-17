import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// `npm run dev` serves the app with hot reload and passes /api on to a running
// monitor server: MONITOR_API=http://127.0.0.1:8080 npm run dev
export default defineConfig({
  plugins: [react()],
  server: {
    host: "127.0.0.1",
    proxy: { "/api": { target: process.env.MONITOR_API ?? "http://127.0.0.1:8080" } },
  },
  build: {
    outDir: "dist",
    target: "es2022",
    // The server's Content-Security-Policy allows files from this origin only.
    assetsInlineLimit: 0,
  },
});
