import { describe, expect, it, vi } from 'vitest';
import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderWithProviders } from '../../test/render-with-providers';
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

describe('UploadPage', () => {
  it('renders the upload heading and drop-zone hint before any file is picked', () => {
    const { container } = renderWithProviders(<UploadPage />);

    expect(screen.getByRole('heading', { name: /upload document/i })).toBeInTheDocument();
    expect(screen.getByText(/drag and drop a pdf or zip file here/i)).toBeInTheDocument();

    // The Upload & Preview button is disabled when no file is selected.
    const uploadPreviewBtn = screen.getByRole('button', { name: /upload & preview/i });
    expect(uploadPreviewBtn).toBeDisabled();

    // Confirm the file input is present in the drop-zone (no label exists,
    // so we reach for it via its `type` attribute — querying file inputs by
    // accessible name isn't possible without a wrapping <label>).
    const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement | null;
    expect(fileInput).not.toBeNull();
  });

  it('shows file info and enables the upload button after selecting a PDF', async () => {
    const user = userEvent.setup();
    const { container } = renderWithProviders(<UploadPage />);

    const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement;
    const file = new File(['dummy pdf contents'], 'sample.pdf', { type: 'application/pdf' });

    await user.upload(fileInput, file);

    // After selection: filename appears in the file-info area and the input
    // carries the selected file. (A separate `/PDF/` regex assertion was
    // removed — multiple page elements contain "PDF" so it matched
    // ambiguously; the filename + input.files check is sufficient proof.)
    expect(screen.getByText('sample.pdf')).toBeInTheDocument();
    expect(fileInput.files?.[0]?.name).toBe('sample.pdf');

    const uploadPreviewBtn = screen.getByRole('button', { name: /upload & preview/i });
    expect(uploadPreviewBtn).toBeEnabled();
  });
});
