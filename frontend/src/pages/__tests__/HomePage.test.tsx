import { describe, expect, it, vi } from 'vitest';
import { screen } from '@testing-library/react';
import { renderWithProviders } from '../../test/render-with-providers';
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

import { sessionsApi } from '../../api/client';

describe('HomePage', () => {
  it('shows the loading state on initial mount', () => {
    // Pending promise — query stays in `isLoading` until it resolves.
    vi.mocked(sessionsApi.list).mockReturnValueOnce(new Promise(() => {}));

    renderWithProviders(<HomePage />);

    expect(screen.getByText(/loading sessions/i)).toBeInTheDocument();
  });

  it('renders the page header and empty state when no sessions exist', async () => {
    vi.mocked(sessionsApi.list).mockResolvedValueOnce({ data: [] });

    renderWithProviders(<HomePage />);

    // After the query resolves, the page header heading + empty-state message
    // should both be visible. `findBy*` waits for the async render to flush.
    expect(await screen.findByRole('heading', { name: /your sessions/i })).toBeInTheDocument();
    expect(screen.getByText(/no sessions yet/i)).toBeInTheDocument();

    // Two "Upload" buttons in the empty state branch — header + empty-state CTA.
    const uploadButtons = screen.getAllByRole('button', { name: /upload/i });
    expect(uploadButtons.length).toBeGreaterThanOrEqual(1);
  });
});
