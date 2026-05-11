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

  // CRITIQUE-r1.md #10 (Cycle 1 fix): close test gaps for source filter,
  // delete confirm, pagination boundary, filtered no-results, and the
  // page-reset behaviour on filter change.

  it('changing the source filter triggers a list call with page=1', async () => {
    vi.mocked(papersApi.list).mockResolvedValue(mockAxiosResponse(emptyList));

    const { user, queryClient } = renderWithProvidersAndUser(<LibraryPage />);
    lastQueryClient = queryClient;

    // Wait for initial mount call to settle so we can isolate the next.
    await waitFor(() => expect(papersApi.list).toHaveBeenCalled());
    vi.mocked(papersApi.list).mockClear();

    const filter = screen.getByLabelText(/filter by source/i) as HTMLSelectElement;
    await user.selectOptions(filter, 'bib');

    await waitFor(() => expect(papersApi.list).toHaveBeenCalled());
    const lastCall = vi.mocked(papersApi.list).mock.calls.at(-1)?.[0];
    expect(lastCall).toMatchObject({ page: 1, source: 'bib' });
  });

  it('cancelling the delete confirm does NOT call papersApi.delete', async () => {
    vi.mocked(papersApi.list).mockResolvedValue(
      mockAxiosResponse({
        items: samplePapers,
        total: samplePapers.length,
        page: 1,
        page_size: 20,
      }),
    );
    const confirmSpy = vi
      .spyOn(window, 'confirm')
      .mockReturnValue(false);

    const { user, queryClient } = renderWithProvidersAndUser(<LibraryPage />);
    lastQueryClient = queryClient;

    // Wait for the papers to render so the Delete buttons exist.
    await screen.findByText('Attention Is All You Need');
    const deleteBtns = screen.getAllByRole('button', { name: /delete/i });
    await user.click(deleteBtns[0]);

    expect(confirmSpy).toHaveBeenCalled();
    expect(papersApi.delete).not.toHaveBeenCalled();
    confirmSpy.mockRestore();
  });

  it('shows the "no papers match your filters" empty state when a search yields zero', async () => {
    // Initial mount: no search → "no papers yet"
    // After search: still empty → "no papers match your filters"
    vi.mocked(papersApi.list).mockResolvedValue(mockAxiosResponse(emptyList));

    const { user, queryClient } = renderWithProvidersAndUser(<LibraryPage />);
    lastQueryClient = queryClient;

    expect(await screen.findByText(/no papers yet/i)).toBeInTheDocument();

    const searchInput = screen.getByLabelText(/search papers/i);
    await user.type(searchInput, 'nomatch');

    expect(
      await screen.findByText(/no papers match your filters/i),
    ).toBeInTheDocument();
  });

  it('pagination next/prev disabled at boundaries; click increments and refetches', async () => {
    // 50 papers → 3 pages (20 + 20 + 10). Page 1: prev disabled, next enabled.
    vi.mocked(papersApi.list).mockResolvedValue(
      mockAxiosResponse({
        items: samplePapers,
        total: 50,
        page: 1,
        page_size: 20,
      }),
    );

    const { user, queryClient } = renderWithProvidersAndUser(<LibraryPage />);
    lastQueryClient = queryClient;

    await screen.findByText('Attention Is All You Need');

    const prevBtn = screen.getByRole('button', { name: /previous/i });
    const nextBtn = screen.getByRole('button', { name: /next/i });
    expect(prevBtn).toBeDisabled();
    expect(nextBtn).not.toBeDisabled();

    vi.mocked(papersApi.list).mockClear();
    await user.click(nextBtn);

    await waitFor(() => expect(papersApi.list).toHaveBeenCalled());
    const params = vi.mocked(papersApi.list).mock.calls.at(-1)?.[0];
    expect(params).toMatchObject({ page: 2 });
  });

  it('uploadBib surfaces parse_warnings in the ErrorBanner', async () => {
    // CRITIQUE-r1.md #6 — warnings are user-visible after successful
    // multi-entry bib import, not silently dropped.
    vi.mocked(papersApi.list).mockResolvedValue(mockAxiosResponse(emptyList));
    vi.mocked(papersApi.uploadBib).mockResolvedValueOnce(
      mockAxiosResponse({
        items: [samplePapers[0]],
        total: 1,
        parse_warnings: ['Entry noTitleKey has no title; skipped'],
      }),
    );

    const { user, queryClient } = renderWithProvidersAndUser(<LibraryPage />);
    lastQueryClient = queryClient;

    // userEvent's .type() treats `{` as a special key syntax; use
    // fireEvent.change to set the raw textarea value verbatim instead.
    const textarea = screen.getByLabelText(/paste bibtex entries/i);
    fireEvent.change(textarea, {
      target: { value: '@misc{noTitleKey, author={Anon.}}' },
    });
    const addBtn = screen.getByRole('button', { name: /add bibtex/i });
    await user.click(addBtn);

    expect(
      await screen.findByText(/Imported 1 paper; 1 entry skipped/i),
    ).toBeInTheDocument();
  });

  it('file-picker .bib upload also surfaces parse_warnings', async () => {
    // CRITIQUE-r1-cycle2.md #C2-3 — Cycle 1's #2 fix wired warnings
    // only on the textarea path. The file-picker path (papersApi.upload
    // with a .bib File) dropped them silently. Cycle 2 hoisted the
    // handler to both paths; this test enforces it.
    vi.mocked(papersApi.list).mockResolvedValue(mockAxiosResponse(emptyList));
    vi.mocked(papersApi.upload).mockResolvedValueOnce(
      mockAxiosResponse({
        items: [samplePapers[1]],
        total: 1,
        parse_warnings: ['Entry someBibKey has no title; skipped'],
      }),
    );

    const { user, queryClient } = renderWithProvidersAndUser(<LibraryPage />);
    lastQueryClient = queryClient;

    const fileInput = screen.getByLabelText(/upload pdf or bib file/i) as HTMLInputElement;
    const bibFile = new File(['@misc{x, author={a}}'], 'refs.bib', {
      type: 'text/x-bibtex',
    });
    await user.upload(fileInput, bibFile);

    expect(
      await screen.findByText(/Imported 1 paper; 1 entry skipped/i),
    ).toBeInTheDocument();
  });
});
