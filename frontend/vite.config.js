import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// In development the dashboard runs on :5173 and forwards API calls to the backend on :8000.
const backend = process.env.GATEWAY_URL || 'http://localhost:8000'

export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      '/api': backend,
      '/v1': backend,
    },
  },
})
