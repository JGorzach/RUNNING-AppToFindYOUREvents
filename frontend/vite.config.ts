import path from "path";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: {
      "@": path.resolve(__dirname, "./src"),
      "@scraper-data": path.resolve(__dirname, "../scraper/bazadanych"),
    },
  },
  server: {
    fs: {
      allow: [".."],
    },
    // API kont (backend/app.py, uvicorn na porcie 8000)
    proxy: { "/api": "http://localhost:8000" },
  },
  preview: {
    proxy: { "/api": "http://localhost:8000" },
  },
});