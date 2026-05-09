import type { ReactElement, ReactNode } from 'react';
import { render, type RenderOptions, type RenderResult } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';

interface ProviderOptions {
  /** Initial route for MemoryRouter. Defaults to '/'. */
  route?: string;
  /** Optional pre-configured QueryClient (test can pre-seed cache). */
  queryClient?: QueryClient;
}

/**
 * Build a fresh QueryClient with retries disabled so failed mocks don't hang
 * tests. Construct one per render — sharing a client across tests pollutes
 * the cache.
 */
export function createTestQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: { retry: false, gcTime: 0 },
      mutations: { retry: false },
    },
  });
}

/**
 * Render a component with the providers it relies on at runtime:
 * QueryClientProvider for TanStack Query and MemoryRouter for react-router.
 * Centralizing this keeps test files focused on the assertion they care about.
 */
export function renderWithProviders(
  ui: ReactElement,
  { route = '/', queryClient, ...rtlOptions }: ProviderOptions & Omit<RenderOptions, 'wrapper'> = {},
): RenderResult & { queryClient: QueryClient } {
  const client = queryClient ?? createTestQueryClient();

  function Wrapper({ children }: { children: ReactNode }) {
    return (
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={[route]}>{children}</MemoryRouter>
      </QueryClientProvider>
    );
  }

  const result = render(ui, { wrapper: Wrapper, ...rtlOptions });
  return { ...result, queryClient: client };
}
