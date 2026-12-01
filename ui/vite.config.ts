import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  build: { outDir: "dist", emptyOutDir: true },
  server: {
    // En développement, l'API tourne dans le serveur Python sur 8756.
    proxy: { "/api": "http://127.0.0.1:8756" },
  },
});
