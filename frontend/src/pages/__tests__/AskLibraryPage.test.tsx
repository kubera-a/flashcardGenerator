import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import { renderWithProvidersAndUser } from '../../test/render-with-providers';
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

import type { RagStreamHandlers, StreamRetrievedItem } from '../../api/rag-stream';
import { streamRagQuery } from '../../api/rag-stream';
import type { RAGCitation, RAGQueryRequest } from '../../types';

// Drive the streamRagQuery mock through a scripted sequence of events.
// Mirrors the helper in ExplainPanel.test.tsx; kept duplicated here so
// each test file is self-contained (vitest module isolation).
type ScriptEvent =
  | { type: 'retrieved'; data: StreamRetrievedItem[] }
  | { type: 'token'; data: string }
  | { type: 'citations'; data: RAGCitation[] }
  | { type: 'error'; data: string };

function makeStreamScript(events: ScriptEvent[]) {
  return async (
    _body: RAGQueryRequest,
    handlers: RagStreamHandlers,
    signal?: AbortSignal,
  ): Promise<void> => {
    for (const ev of events) {
      if (signal?.aborted) return;
      await Promise.resolve();
      switch (ev.type) {
        case 'retrieved':
          handlers.onRetrieved?.(ev.data);
          break;
        case 'token':
          handlers.onToken?.(ev.data);
          break;
        case 'citations':
          handlers.onCitations?.(ev.data);
          break;
        case 'error':
          handlers.onError?.(ev.data);
          break;
      }
    }
    handlers.onDone?.();
  };
}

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
});
