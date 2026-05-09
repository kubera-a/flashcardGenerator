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
    // Per-test isolation defaults (Finding #4, #10):
    //   clearMocks    → call history wiped between tests (drop per-describe boilerplate).
    //   restoreMocks  → spies created via vi.spyOn are restored to originals.
    //   mockReset     → reset implementations to vi.fn() defaults; combined with clearMocks
    //                   this is the strongest "clean slate" stance.
    clearMocks: true,
    restoreMocks: true,
    mockReset: true,
    // Use forks for jsdom + React 19 isolation (Finding #11). Threads share the
    // same V8 isolate per worker, which has caused intermittent React-19
    // concurrent-feature pollution in some suites. Forks pay a small startup
    // cost in exchange for hard isolation.
    pool: 'forks',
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
      // thresholds: { lines: 60, branches: 50, functions: 50, statements: 60 },
    },
  },
});
