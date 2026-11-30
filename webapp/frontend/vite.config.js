import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// npm run dev: http://127.0.0.1:5173 with the Django server on 8000. npm run build: dist/ served by Django.
export default defineConfig({
  plugins: [react()],
  server: { host: "127.0.0.1", proxy: { "/api": "http://127.0.0.1:8000", "/uplink": "http://127.0.0.1:8000" } },
});
