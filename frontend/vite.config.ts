import { defineConfig, loadEnv } from "vite";
export default defineConfig(({ mode }) => {
  const target =
    loadEnv(mode, ".", "API_").API_TARGET || "http://127.0.0.1:8000";
  const server = {
    host: "127.0.0.1",
    proxy: { "/v1": { target, changeOrigin: true } },
  };
  return { server, preview: server, build: { assetsInlineLimit: 500000 } };
});
