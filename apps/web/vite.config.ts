import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

const apiTarget = process.env.CFA_VITE_API_TARGET ?? "http://127.0.0.1:8001";
const reload = process.env.CFA_DEV_RELOAD !== "false";

export default defineConfig(({ command, isPreview }) => ({
  base: "/app/",
  publicDir: command === "serve" && !isPreview ? ".vite/notices" : "public",
  plugins: [react()],
  server: {
    host: "localhost",
    port: 8000,
    strictPort: true,
    watch: reload ? undefined : null,
    ws: reload ? undefined : false,
    proxy: {
      "/api": { target: apiTarget, changeOrigin: false },
      "/health": { target: apiTarget, changeOrigin: false },
    },
  },
  build: {
    outDir: "dist",
    sourcemap: false,
    rolldownOptions: {
      output: {
        // The native sign-in form shares the primary font before the SPA loads.
        assetFileNames: ({ names }) =>
          names.includes("space-grotesk-latin-wght-normal.woff2")
            ? "assets/[name][extname]"
            : "assets/[name]-[hash][extname]",
      },
    },
  },
}));
