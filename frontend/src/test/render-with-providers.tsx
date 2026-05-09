import type { ReactElement, ReactNode } from 'react';
import { render, type RenderOptions, type RenderResult } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
// NOTE: data routers (loaders/actions) need createMemoryRouter — swap if needed in M7.
import { MemoryRouter } from 'react-router-dom';
import userEvent from '@testing-library/user-event';
import type { AxiosResponse } from 'axios';

interface ProviderOptions {
  /** Initial route for MemoryRouter. Defaults to '/'. */
  route?: string;
  /** Optional pre-configured QueryClient (test can pre-seed cache). */
  queryClient?: QueryClient;
  /**
   * Hook to seed the QueryClient cache before rendering — e.g.
   *   seedQueries: (qc) => qc.setQueryData(['sessions'], [...])
   * Runs after the client is constructed but before <ui /> mounts.
   */
  seedQueries?: (queryClient: QueryClient) => void;
}

/**
 * Build a fresh QueryClient with retries disabled so failed mocks don't hang
 * tests. Construct one per render — sharing a client across tests pollutes
 * the cache.
 *
 * The `refetch*: false` defaults exist to keep the test environment quiet, but
 * note: TanStack Query takes the most specific value, so a component-level
 * setting (e.g., HomePage's `refetchInterval: 5000`) overrides these defaults
 * (Cycle 2 Finding #7). The real safety net against in-flight queries leaking
 * across tests is `queryClient.clear()` in `afterEach`.
 */
export function createTestQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        retry: false,
        gcTime: 0,
        refetchInterval: false,
        refetchOnWindowFocus: false,
        refetchOnReconnect: false,
        refetchOnMount: false, // Cycle 2 Finding #10 — match the other refetch defaults.
      },
      mutations: { retry: false },
    },
  });
}

/**
 * Minimal `AxiosResponse` stub for mocking — tests usually only care about
 * `data`, but `vi.mocked(api).mockResolvedValueOnce(...)` requires the full
 * shape. Use this instead of `as unknown as Awaited<ReturnType<...>>` casts
 * (Cycle 2 Finding #3).
 *
 * Usage:
 *   vi.mocked(sessionsApi.list).mockResolvedValueOnce(mockAxiosResponse([]));
 */
export function mockAxiosResponse<T>(data: T): AxiosResponse<T> {
  return {
    data,
    status: 200,
    statusText: 'OK',
    headers: {},
    config: {} as AxiosResponse<T>['config'],
  };
}

/**
 * Render a component with the providers it relies on at runtime:
 * QueryClientProvider for TanStack Query and MemoryRouter for react-router.
 * Centralizing this keeps test files focused on the assertion they care about.
 *
 * Returns the standard RTL `RenderResult` plus the constructed `queryClient`,
 * which tests can use to call `setQueryData`, `invalidateQueries`, or `clear`
 * for explicit cleanup.
 */
export function renderWithProviders(
  ui: ReactElement,
  {
    route = '/',
    queryClient,
    seedQueries,
    ...rtlOptions
  }: ProviderOptions & Omit<RenderOptions, 'wrapper'> = {},
): RenderResult & { queryClient: QueryClient } {
  const client = queryClient ?? createTestQueryClient();
  if (seedQueries) {
    seedQueries(client);
  }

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

/**
 * Same as `renderWithProviders` but also returns a fresh `userEvent` instance.
 * Lifts the boilerplate `const user = userEvent.setup()` out of every
 * interaction-driven test (Finding #6).
 *
 * Usage:
 *   const { user } = renderWithProvidersAndUser(<UploadPage />);
 *   await user.upload(input, file);
 */
export function renderWithProvidersAndUser(
  ui: ReactElement,
  options: ProviderOptions & Omit<RenderOptions, 'wrapper'> & {
    userEventOptions?: Parameters<typeof userEvent.setup>[0];
  } = {},
): RenderResult & { queryClient: QueryClient; user: ReturnType<typeof userEvent.setup> } {
  const { userEventOptions, ...providerOptions } = options;
  const user = userEvent.setup(userEventOptions);
  const result = renderWithProviders(ui, providerOptions);
  return { ...result, user };
}
