import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// https://vite.dev/config/
export default defineConfig({
  plugins: [react()],
  server: {
    // 배포에서는 CloudFront가 /api를 백엔드로 보냅니다. 개발 때도 같은 오리진으로 보이게 합니다.
    proxy: { "/api": "http://127.0.0.1:8000" },
  },
});
