import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The dev server forwards /api to the FastAPI backend, so the browser sees ONE origin:
// the login cookie just works and no CORS setup is needed.
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    // xfwd: send X-Forwarded-For, so the backend's per-IP login/sign-up limits see the real client
    // (uvicorn runs with --proxy-headers --forwarded-allow-ips 127.0.0.1)
    proxy: { "/api": { target: "http://localhost:8010", xfwd: true } },
    // the project lives on the Windows drive (/mnt/c); WSL can't see file-change events there
    watch: { usePolling: true, interval: 300 },
  },
});
