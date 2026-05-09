import { defineConfig } from 'vitest/config';
import react from '@vitejs/plugin-react';

// Vitest configuration. Kept separate from `vite.config.ts` so the dev/build
// pipeline doesn't pay for jsdom/setup parsing on every Vite invocation.
export default defineConfig({
  plugins: [react()],
  test: {
    environment: 'jsdom',
    globals: true,
    setupFiles: ['./src/setupTests.ts'],
    css: false,
    coverage: {
      provider: 'v8',
      reporter: ['text', 'html'],
      include: ['src/**/*.{ts,tsx}'],
      exclude: [
        'src/**/*.d.ts',
        'src/**/__tests__/**',
        'src/test/**',
        'src/setupTests.ts',
        'src/main.tsx',
        'src/types/**',
      ],
    },
  },
});
