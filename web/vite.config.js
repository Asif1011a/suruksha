import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Proxies API calls to FastAPI in dev so the browser never needs CORS headers --
// `npm run dev` here assumes `uvicorn api.main:app` is running on :8000.
export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      "/v1": "http://localhost:8000",
      "/healthz": "http://localhost:8000",
    },
  },
});
