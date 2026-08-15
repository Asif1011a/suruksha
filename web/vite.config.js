import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Proxies API calls to FastAPI so the browser never needs CORS headers --
// assumes `uvicorn api.main:app` is running on :8000. Vite reads `server.proxy`
// for `npm run dev` and `preview.proxy` for `npm run preview` *separately* --
// they don't share config even though they look like they should. Without
// preview.proxy, `npm run build && npm run preview` (the standard "does the
// production bundle actually work" check) served a page whose every /v1 and
// /healthz call 404'd, because there was nothing to route them to the API --
// caught only by actually running the built bundle against a real backend,
// not by `npm run build` exiting 0. api/main.py has no static-file serving of
// its own, so *some* reverse proxy (this one for local verification, a real
// one -- nginx, Caddy -- for an actual deployment) has to exist in front of
// the built bundle; there's no production serving path documented or
// automated yet beyond this.
const proxy = {
  "/v1": "http://localhost:8000",
  "/healthz": "http://localhost:8000",
};

export default defineConfig({
  plugins: [react()],
  server: { proxy },
  preview: { proxy },
});
