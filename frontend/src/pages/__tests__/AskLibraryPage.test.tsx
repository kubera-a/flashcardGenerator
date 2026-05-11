import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import { renderWithProvidersAndUser, mockAxiosResponse } from '../../test/render-with-providers';
import { makeStreamScript } from '../../test/stream-script';
import AskLibraryPage from '../AskLibraryPage';

vi.mock('../../api/rag-stream', async () => {
  const actual =
    await vi.importActual<typeof import('../../api/rag-stream')>(
      '../../api/rag-stream',
    );
  return {
    ...actual,
    streamRagQuery: vi.fn(),
  };
});

// R4 (CRITIQUE-r3.md #6) — AskLibrary now falls back to the JSON
// endpoint when the SSE stream can't open. Mock both surfaces.
vi.mock('../../api/client', () => ({
  ragApi: {
    query: vi.fn(),
  },
}));

import { streamRagQuery, FatalStreamError } from '../../api/rag-stream';
import { ragApi } from '../../api/client';

// CRITIQUE-r3.md #5 — `makeStreamScript` extracted to
// `frontend/src/test/stream-script.ts` (was duplicated here and in
// ExplainPanel.test.tsx).

beforeEach(() => {
  vi.clearAllMocks();
});

afterEach(() => {
  vi.clearAllMocks();
});

describe('AskLibraryPage', () => {
  it('renders the empty state on mount', () => {
    renderWithProvidersAndUser(<AskLibraryPage />);
    expect(
      screen.getByText(/ask any question about your library/i),
    ).toBeInTheDocument();
    expect(streamRagQuery).not.toHaveBeenCalled();
    // The submit button is disabled until the user types something.
    const askBtn = screen.getByRole('button', { name: /^ask$/i });
    expect(askBtn).toBeDisabled();
  });

  it('streams tokens and renders citations grouped by paper_id', async () => {
    vi.mocked(streamRagQuery).mockImplementation(
      makeStreamScript([
        { type: 'retrieved', data: [] },
        { type: 'token', data: 'Multi-head ' },
        { type: 'token', data: 'attention is...' },
        {
          type: 'citations',
          data: [
            { chunk_id: 7, paper_id: 42, page: 4, quote: 'q1' },
            { chunk_id: 8, paper_id: 42, page: 5, quote: 'q2' },
            { chunk_id: 21, paper_id: 99, page: 2, quote: 'q3' },
          ],
        },
      ]),
    );

    const { user } = renderWithProvidersAndUser(<AskLibraryPage />);

    await user.type(screen.getByLabelText(/^question$/i), 'What is attention?');
    await user.click(screen.getByRole('button', { name: /^ask$/i }));

    await waitFor(() => {
      expect(streamRagQuery).toHaveBeenCalled();
    });
    const [body] = vi.mocked(streamRagQuery).mock.calls[0];
    expect(body).toEqual({
      query: 'What is attention?',
      paper_id: null,
      top_k: 8,
    });

    expect(
      await screen.findByText(/multi-head attention is/i),
    ).toBeInTheDocument();

    // Citations grouped by paper_id — Paper 42 has 2 footnotes, Paper
    // 99 has 1. Each renders inside a dedicated group with a data-testid
    // for stable selection.
    expect(
      await screen.findByTestId('ask-library-paper-42'),
    ).toBeInTheDocument();
    expect(screen.getByTestId('ask-library-paper-99')).toBeInTheDocument();

    // Empty-state copy is gone now that we have results.
    expect(
      screen.queryByText(/ask any question about your library/i),
    ).not.toBeInTheDocument();

    // Regenerate button is in the answer footer.
    expect(
      screen.getAllByRole('button', { name: /^regenerate$/i }).length,
    ).toBeGreaterThanOrEqual(1);
  });

  it('renders an ErrorBanner when the stream emits a terminal error event', async () => {
    vi.mocked(streamRagQuery).mockImplementation(
      makeStreamScript([
        { type: 'retrieved', data: [] },
        { type: 'error', data: 'upstream_error: overloaded_error' },
      ]),
    );

    const { user } = renderWithProvidersAndUser(<AskLibraryPage />);
    await user.type(screen.getByLabelText(/^question$/i), 'anything');
    await user.click(screen.getByRole('button', { name: /^ask$/i }));

    expect(
      await screen.findByText(/overloaded_error/i),
    ).toBeInTheDocument();
    expect(screen.getByRole('alert')).toBeInTheDocument();
    // Regenerate button is offered next to the error banner.
    expect(
      screen.getByRole('button', { name: /^regenerate$/i }),
    ).toBeInTheDocument();
  });

  it('Regenerate reissues the stream call with the last submitted query', async () => {
    vi.mocked(streamRagQuery)
      .mockImplementationOnce(
        makeStreamScript([
          { type: 'retrieved', data: [] },
          { type: 'token', data: 'first answer' },
          { type: 'citations', data: [] },
        ]),
      )
      .mockImplementationOnce(
        makeStreamScript([
          { type: 'retrieved', data: [] },
          { type: 'token', data: 'second answer' },
          { type: 'citations', data: [] },
        ]),
      );

    const { user } = renderWithProvidersAndUser(<AskLibraryPage />);
    await user.type(screen.getByLabelText(/^question$/i), 'Q');
    await user.click(screen.getByRole('button', { name: /^ask$/i }));

    expect(await screen.findByText(/first answer/i)).toBeInTheDocument();

    // Regenerate is shown inside the answer footer after success.
    const regen = await screen.findByRole('button', {
      name: /^regenerate$/i,
    });
    await user.click(regen);

    await waitFor(() => {
      expect(streamRagQuery).toHaveBeenCalledTimes(2);
    });
    expect(await screen.findByText(/second answer/i)).toBeInTheDocument();
    expect(screen.queryByText(/first answer/i)).not.toBeInTheDocument();
  });

  // CRITIQUE-r3.md #4 — streaming answer text must be inside an
  // `aria-live="polite"` region so screen readers announce tokens
  // as they arrive.
  it('wraps the streaming answer in an aria-live region', async () => {
    vi.mocked(streamRagQuery).mockImplementation(
      makeStreamScript([
        { type: 'retrieved', data: [] },
        { type: 'token', data: 'live region content' },
        { type: 'citations', data: [] },
      ]),
    );

    const { user } = renderWithProvidersAndUser(<AskLibraryPage />);
    await user.type(screen.getByLabelText(/^question$/i), 'q');
    await user.click(screen.getByRole('button', { name: /^ask$/i }));

    const answer = await screen.findByText(/live region content/i);
    expect(answer).toHaveAttribute('aria-live', 'polite');
    expect(answer).toHaveAttribute('aria-atomic', 'false');
  });

  // R4 (CRITIQUE-r3.md #6) — Ask Library now mirrors ExplainPanel's
  // stream-then-JSON fallback ladder. The asymmetry the R3 reviewer
  // flagged ("Ask Library is stuck on networks that strip
  // text/event-stream") is gone: the user gets a one-shot answer
  // from /rag/query instead of a generic "stream failed" banner that
  // Regenerate would just re-fail on.
  it('falls back to the JSON endpoint when the stream cannot open', async () => {
    vi.mocked(streamRagQuery).mockRejectedValueOnce(
      new FatalStreamError('RAG stream failed: 500 Server Error'),
    );
    vi.mocked(ragApi.query).mockResolvedValueOnce(
      mockAxiosResponse({
        answer: 'JSON-path answer from Ask Library fallback.',
        citations: [
          { chunk_id: 7, paper_id: 42, page: 4, quote: 'fallback q' },
        ],
      }),
    );

    const { user } = renderWithProvidersAndUser(<AskLibraryPage />);
    await user.type(screen.getByLabelText(/^question$/i), 'What is X?');
    await user.click(screen.getByRole('button', { name: /^ask$/i }));

    await waitFor(() => {
      expect(streamRagQuery).toHaveBeenCalled();
      expect(ragApi.query).toHaveBeenCalledWith({
        query: 'What is X?',
        paper_id: null,
        top_k: 8,
      });
    });

    expect(
      await screen.findByText(/json-path answer from ask library fallback/i),
    ).toBeInTheDocument();
  });

  // CRITIQUE-r3.md #11 — when AskLibraryPage unmounts mid-stream the
  // cleanup useEffect must abort the in-flight stream. Without this
  // an answer the user will never see keeps streaming bytes.
  it('aborts the in-flight stream when the page unmounts', async () => {
    const abortSpy = vi.fn();
    vi.mocked(streamRagQuery).mockImplementation(
      async (_body, _handlers, signal) => {
        signal?.addEventListener('abort', abortSpy);
        // Never resolve — simulate an in-flight stream.
        await new Promise(() => {});
      },
    );

    const { user, unmount } = renderWithProvidersAndUser(<AskLibraryPage />);
    await user.type(screen.getByLabelText(/^question$/i), 'q');
    await user.click(screen.getByRole('button', { name: /^ask$/i }));

    await waitFor(() => {
      expect(streamRagQuery).toHaveBeenCalled();
    });

    unmount();
    expect(abortSpy).toHaveBeenCalled();
  });
});
