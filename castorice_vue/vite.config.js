import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

export default defineConfig({
  plugins: [vue({
    // Media under public/ (logo, avatars, intro video, music) is kept out of git.
    // Leave absolute URLs such as /images/logo.png as plain URLs instead of build
    // imports, so a checkout without those files still builds. When the files
    // exist they are served from the same paths, so nothing changes.
    template: { transformAssetUrls: { includeAbsolute: false } },
  })],
  server: {
    port: 5173,
    proxy: {
      '/api': {
        target: 'http://localhost:8000',
        changeOrigin: true,
      },
      '/uploads': {
        target: 'http://localhost:8000',
        changeOrigin: true,
      },
      '/settings-assets': {
        target: 'http://127.0.0.1:8000',
        changeOrigin: true,
      }
    }
  }
})
