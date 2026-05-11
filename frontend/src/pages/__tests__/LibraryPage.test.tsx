import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import {
  renderWithProviders,
  renderWithProvidersAndUser,
  mockAxiosResponse,
} from '../../test/render-with-providers';
import LibraryPage from '../LibraryPage';

vi.mock('../../api/client', () => ({
  papersApi: {
    upload: vi.fn(),
    uploadBib: vi.fn(),
    list: vi.fn(),
    get: vi.fn(),
    delete: vi.fn(),
    createFromMetadata: vi.fn(),
  },
}));

const { navigateSpy } = vi.hoisted(() => ({ navigateSpy: vi.fn() }));
vi.mock('react-router-dom', async () => {
  const actual = await vi.importActual<typeof import('react-router-dom')>(
    'react-router-dom',
  );
  return {
    ...actual,
    useNavigate: () => navigateSpy,
  };
});

import { papersApi } from '../../api/client';

const emptyList = {
  items: [],
  total: 0,
  page: 1,
  page_size: 20,
};

const samplePapers = [
  {
    id: 1,
    title: 'Attention Is All You Need',
    authors: 'Vaswani et al.',
    year: 2017,
    source: 'upload',
    chunks_count: 12,
    embedding_status_summary: { pending: 0, ready: 12, failed: 0 },
    created_at: '2026-05-12T00:00:00Z',
  },
  {
    id: 2,
    title: 'BERT Pre-training',
    authors: 'Devlin et al.',
    year: 2019,
    source: 'bib',
    chunks_count: 0,
    embedding_status_summary: { pending: 0, ready: 0, failed: 0 },
    created_at: '2026-05-12T00:01:00Z',
  },
];

let lastQueryClient: ReturnType<typeof renderWithProviders>['queryClient'] | null = null;

afterEach(() => {
  lastQueryClient?.clear();
  lastQueryClient = null;
  vi.clearAllMocks();
});

describe('LibraryPage', () => {
  it('renders the empty state when no papers exist', async () => {
    vi.mocked(papersApi.list).mockResolvedValueOnce(mockAxiosResponse(emptyList));

    const { queryClient } = renderWithProviders(<LibraryPage />);
    lastQueryClient = queryClient;

    expect(
      await screen.findByText(/no papers yet/i),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('heading', { level: 1, name: /^library$/i }),
    ).toBeInTheDocument();
  });

  it('renders papers from the mocked list', async () => {
    vi.mocked(papersApi.list).mockResolvedValueOnce(
      mockAxiosResponse({
        items: samplePapers,
        total: samplePapers.length,
        page: 1,
        page_size: 20,
      }),
    );

    const { queryClient } = renderWithProviders(<LibraryPage />);
    lastQueryClient = queryClient;

    expect(
      await screen.findByText('Attention Is All You Need'),
    ).toBeInTheDocument();
    expect(screen.getByText('BERT Pre-training')).toBeInTheDocument();
    // Source badges
    const upload = screen.getByText('upload');
    expect(upload).toBeInTheDocument();
    // Total count text
    expect(screen.getByText(/2 papers/i)).toBeInTheDocument();
  });

  describe('search debounce', () => {
    beforeEach(() => {
      vi.useFakeTimers();
    });
    afterEach(() => {
      vi.useRealTimers();
    });

    it('debounces the search input — typing fires exactly one list call after 300ms', async () => {
      vi.mocked(papersApi.list).mockResolvedValue(mockAxiosResponse(emptyList));

      // Use fireEvent.change for raw state updates without userEvent's
      // internal clock; we control time ourselves with fake timers.
      const { queryClient } = renderWithProviders(<LibraryPage />);
      lastQueryClient = queryClient;

      // Initial mount fires one list call with empty search. We
      // can't use `waitFor` (it uses real timers), so flush microtasks
      // by advancing the fake clock zero ms.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });
      expect(papersApi.list).toHaveBeenCalledTimes(1);

      const searchInput = screen.getByLabelText(/search papers/i);

      // Simulate three keystrokes within the debounce window.
      fireEvent.change(searchInput, { target: { value: 't' } });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(50);
      });
      fireEvent.change(searchInput, { target: { value: 'tr' } });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(50);
      });
      fireEvent.change(searchInput, { target: { value: 'trans' } });

      // Still under the 300ms window since the last change.
      expect(papersApi.list).toHaveBeenCalledTimes(1);

      // Pass the debounce threshold for the most-recent value.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(350);
      });

      expect(papersApi.list).toHaveBeenCalledTimes(2);
      const lastCallParams = vi.mocked(papersApi.list).mock.calls[1][0];
      expect(lastCallParams).toMatchObject({ search: 'trans' });
    });
  });

  it('triggers papersApi.upload when a file is selected', async () => {
    vi.mocked(papersApi.list).mockResolvedValue(mockAxiosResponse(emptyList));
    vi.mocked(papersApi.upload).mockResolvedValueOnce(
      mockAxiosResponse(samplePapers[0]),
    );

    const { user, queryClient } = renderWithProvidersAndUser(<LibraryPage />);
    lastQueryClient = queryClient;

    const fileInput = screen.getByLabelText(/upload pdf or bib file/i) as HTMLInputElement;
    const file = new File(['fake'], 'paper.pdf', { type: 'application/pdf' });
    await user.upload(fileInput, file);

    await waitFor(() => {
      expect(papersApi.upload).toHaveBeenCalledTimes(1);
    });
    expect(papersApi.upload).toHaveBeenCalledWith(expect.objectContaining({
      name: 'paper.pdf',
    }));
  });

  it('renders an upload error in the ErrorBanner when papersApi.upload rejects', async () => {
    vi.mocked(papersApi.list).mockResolvedValue(mockAxiosResponse(emptyList));
    vi.mocked(papersApi.upload).mockRejectedValueOnce(new Error('network down'));

    const { user, queryClient } = renderWithProvidersAndUser(<LibraryPage />);
    lastQueryClient = queryClient;

    const fileInput = screen.getByLabelText(/upload pdf or bib file/i) as HTMLInputElement;
    const file = new File(['fake'], 'paper.pdf', { type: 'application/pdf' });
    await user.upload(fileInput, file);

    expect(await screen.findByText(/upload failed: network down/i)).toBeInTheDocument();
  });
});
