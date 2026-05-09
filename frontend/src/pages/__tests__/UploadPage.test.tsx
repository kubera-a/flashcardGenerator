import { afterEach, describe, expect, it, vi } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import {
  renderWithProviders,
  renderWithProvidersAndUser,
  mockAxiosResponse,
} from '../../test/render-with-providers';
import UploadPage from '../UploadPage';

// Mock the API client at the module boundary; UploadPage uses several
// mutations that all flow through `sessionsApi`.
vi.mock('../../api/client', () => ({
  sessionsApi: {
    upload: vi.fn(),
    uploadPreview: vi.fn(),
    uploadMarkdownPreview: vi.fn(),
    startGeneration: vi.fn(),
  },
}));

// Hoisted spy for useNavigate (Finding #2). importActual preserves
// MemoryRouter so renderWithProviders still works.
const { navigateSpy } = vi.hoisted(() => ({ navigateSpy: vi.fn() }));
vi.mock('react-router-dom', async () => {
  const actual = await vi.importActual<typeof import('react-router-dom')>('react-router-dom');
  return {
    ...actual,
    useNavigate: () => navigateSpy,
  };
});

import { sessionsApi } from '../../api/client';

let lastQueryClient: ReturnType<typeof renderWithProviders>['queryClient'] | null = null;
afterEach(() => {
  lastQueryClient?.clear();
  lastQueryClient = null;
});

describe('UploadPage', () => {
  it('renders the upload heading and drop-zone hint before any file is picked', () => {
    const { queryClient } = renderWithProviders(<UploadPage />);
    lastQueryClient = queryClient;

    expect(screen.getByRole('heading', { name: /upload document/i })).toBeInTheDocument();
    expect(screen.getByText(/drag and drop a pdf or zip file here/i)).toBeInTheDocument();

    // The Upload & Preview button is disabled when no file is selected.
    const uploadPreviewBtn = screen.getByRole('button', { name: /upload & preview/i });
    expect(uploadPreviewBtn).toBeDisabled();

    // Finding #5 — the file input now carries an aria-label, so we can find it
    // by its accessible name instead of reaching through the DOM tree.
    expect(screen.getByLabelText(/upload pdf or zip file/i)).toBeInTheDocument();
  });

  it('shows file info and enables the upload button after selecting a PDF', async () => {
    // Finding #6 — use the helper that returns a fresh userEvent instance.
    const { user, queryClient } = renderWithProvidersAndUser(<UploadPage />);
    lastQueryClient = queryClient;

    const fileInput = screen.getByLabelText(/upload pdf or zip file/i) as HTMLInputElement;
    const file = new File(['dummy pdf contents'], 'sample.pdf', { type: 'application/pdf' });

    await user.upload(fileInput, file);

    // After selection: filename appears in the file-info area and the input
    // carries the selected file.
    expect(screen.getByText('sample.pdf')).toBeInTheDocument();
    expect(fileInput.files?.[0]?.name).toBe('sample.pdf');

    const uploadPreviewBtn = screen.getByRole('button', { name: /upload & preview/i });
    expect(uploadPreviewBtn).toBeEnabled();
  });

  it('navigates to /review/:id after a successful Quick Generate upload', async () => {
    // Cycle 1 Finding #2 — exercise the click → mutation → navigate wiring
    // that's currently unverified.
    vi.mocked(sessionsApi.upload).mockResolvedValueOnce(mockAxiosResponse({ id: 42 }));

    const { user, queryClient } = renderWithProvidersAndUser(<UploadPage />);
    lastQueryClient = queryClient;

    const fileInput = screen.getByLabelText(/upload pdf or zip file/i) as HTMLInputElement;
    const file = new File(['dummy pdf contents'], 'sample.pdf', { type: 'application/pdf' });
    await user.upload(fileInput, file);

    const quickGenBtn = screen.getByRole('button', { name: /quick generate/i });
    await user.click(quickGenBtn);

    await waitFor(() => {
      expect(navigateSpy).toHaveBeenCalledWith('/review/42');
    });
    expect(sessionsApi.upload).toHaveBeenCalledTimes(1);
  });

  it('shows the page-selection preview after Upload & Preview succeeds', async () => {
    // Cycle 2 Finding #2 — the dominant production path is uploadPreview
    // (page selection), not the legacy Quick Generate. This test asserts the
    // preview screen renders with the expected page count.
    vi.mocked(sessionsApi.uploadPreview).mockResolvedValueOnce(
      mockAxiosResponse({
        session_id: 7,
        filename: 'sample.pdf',
        page_count: 3,
        file_size: 1024,
        title: null,
        author: null,
        thumbnails: [
          { page_index: 0, thumbnail: '' },
          { page_index: 1, thumbnail: '' },
          { page_index: 2, thumbnail: '' },
        ],
      }),
    );

    const { user, queryClient } = renderWithProvidersAndUser(<UploadPage />);
    lastQueryClient = queryClient;

    const fileInput = screen.getByLabelText(/upload pdf or zip file/i) as HTMLInputElement;
    const file = new File(['dummy pdf contents'], 'sample.pdf', { type: 'application/pdf' });
    await user.upload(fileInput, file);

    await user.click(screen.getByRole('button', { name: /upload & preview/i }));

    expect(await screen.findByRole('heading', { name: /select pages/i })).toBeInTheDocument();
    expect(screen.getByText(/3 of 3 pages selected/i)).toBeInTheDocument();
    expect(sessionsApi.uploadPreview).toHaveBeenCalledTimes(1);
  });

  it('shows an error message when sessionsApi.upload rejects', async () => {
    // Cycle 1 Finding #9 — error-render branch was uncovered.
    vi.mocked(sessionsApi.upload).mockRejectedValueOnce(new Error('upload failed'));

    const { user, queryClient } = renderWithProvidersAndUser(<UploadPage />);
    lastQueryClient = queryClient;

    const fileInput = screen.getByLabelText(/upload pdf or zip file/i) as HTMLInputElement;
    const file = new File(['dummy pdf contents'], 'sample.pdf', { type: 'application/pdf' });
    await user.upload(fileInput, file);

    const quickGenBtn = screen.getByRole('button', { name: /quick generate/i });
    await user.click(quickGenBtn);

    expect(await screen.findByText(/error uploading file/i)).toBeInTheDocument();
    expect(navigateSpy).not.toHaveBeenCalled();
  });
});
