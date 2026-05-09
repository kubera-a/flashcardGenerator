import { afterEach, describe, expect, it, vi } from 'vitest';
import { screen } from '@testing-library/react';
import {
  renderWithProviders,
  renderWithProvidersAndUser,
  mockAxiosResponse,
} from '../../test/render-with-providers';
import HomePage from '../HomePage';

// Mock at the API-client boundary so the component's data fetching exercises
// the real react-query path without hitting axios or the network. Each test
// reassigns the resolved value so the loading vs. resolved branches are both
// reachable from a single mock surface.
vi.mock('../../api/client', () => ({
  sessionsApi: {
    list: vi.fn(),
    rename: vi.fn(),
    delete: vi.fn(),
  },
  exportApi: {
    exportSession: vi.fn(),
  },
}));

// Hoist a spy for useNavigate so tests can assert on programmatic navigation
// (Finding #2). `vi.importActual` preserves MemoryRouter / Routes / etc. so
// renderWithProviders' MemoryRouter still works.
const { navigateSpy } = vi.hoisted(() => ({ navigateSpy: vi.fn() }));
vi.mock('react-router-dom', async () => {
  const actual = await vi.importActual<typeof import('react-router-dom')>('react-router-dom');
  return {
    ...actual,
    useNavigate: () => navigateSpy,
  };
});

import { sessionsApi } from '../../api/client';

// `mockReset: true` (vitest.config) resets vi.fn() implementations between
// tests, but it does NOT cancel in-flight queries on a torn-down QueryClient.
// We capture the queryClient from each render and clear it explicitly to
// drop any pending promises (defensive — `gcTime: 0` and the disabled refetch
// options in createTestQueryClient already do most of this work).
let lastQueryClient: ReturnType<typeof renderWithProviders>['queryClient'] | null = null;
afterEach(() => {
  lastQueryClient?.clear();
  lastQueryClient = null;
});

describe('HomePage', () => {
  it('shows the loading state on initial mount and resolves to the empty state', async () => {
    // Cycle 1 Finding #1 — manually resolvable promise. We assert the loading
    // branch BEFORE resolving, then resolve in-test so no promise leaks past
    // test end.
    let resolveList: (value: ReturnType<typeof mockAxiosResponse<never[]>>) => void = () => {};
    const listPromise = new Promise<ReturnType<typeof mockAxiosResponse<never[]>>>((resolve) => {
      resolveList = resolve;
    });
    vi.mocked(sessionsApi.list).mockReturnValueOnce(listPromise);

    const { queryClient } = renderWithProviders(<HomePage />);
    lastQueryClient = queryClient;

    // Loading branch: synchronous render, before queryFn resolves.
    expect(screen.getByText(/loading sessions/i)).toBeInTheDocument();

    // Resolve and let react-query flush. `findByText` polls until the element
    // appears — its retry loop is what flushes the microtask queue.
    resolveList(mockAxiosResponse([]));
    expect(await screen.findByText(/no sessions yet/i)).toBeInTheDocument();
  });

  it('renders the page header and empty state when no sessions exist', async () => {
    vi.mocked(sessionsApi.list).mockResolvedValueOnce(mockAxiosResponse([]));

    const { queryClient } = renderWithProviders(<HomePage />);
    lastQueryClient = queryClient;

    // After the query resolves, the page header heading + empty-state message
    // should both be visible. `findBy*` waits for the async render to flush.
    expect(await screen.findByRole('heading', { name: /your sessions/i })).toBeInTheDocument();
    expect(screen.getByText(/no sessions yet/i)).toBeInTheDocument();

    // Finding #8 — pin the actual count: header CTA "Upload New PDF" +
    // empty-state CTA "Upload PDF".
    const uploadButtons = screen.getAllByRole('button', { name: /upload/i });
    expect(uploadButtons).toHaveLength(2);
    expect(screen.getByRole('button', { name: /upload new pdf/i })).toBeInTheDocument();
  });

  it('navigates to /upload when the header upload button is clicked', async () => {
    // Cycle 1 Finding #2 — assert the click-handler actually navigates.
    vi.mocked(sessionsApi.list).mockResolvedValueOnce(mockAxiosResponse([]));

    const { user, queryClient } = renderWithProvidersAndUser(<HomePage />);
    lastQueryClient = queryClient;

    const uploadBtn = await screen.findByRole('button', { name: /upload new pdf/i });
    await user.click(uploadBtn);

    expect(navigateSpy).toHaveBeenCalledWith('/upload');
  });

  it('shows an error message when sessionsApi.list rejects', async () => {
    // Finding #9 — error branch was previously uncovered.
    vi.mocked(sessionsApi.list).mockRejectedValueOnce(new Error('network down'));

    const { queryClient } = renderWithProviders(<HomePage />);
    lastQueryClient = queryClient;

    expect(await screen.findByText(/error loading sessions/i)).toBeInTheDocument();
  });
});
