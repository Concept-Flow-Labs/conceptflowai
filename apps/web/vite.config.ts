import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  base: "/app/",
  plugins: [react()],
  server: {
    host: "localhost",
    port: 8000,
    strictPort: true,
    proxy: {
      "/api": { target: "http://127.0.0.1:8001", changeOrigin: false },
      "/health": { target: "http://127.0.0.1:8001", changeOrigin: false },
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
});
