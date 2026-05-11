import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import { renderWithProvidersAndUser, mockAxiosResponse } from '../../../test/render-with-providers';
import { makeStreamScript } from '../../../test/stream-script';
import { ExplainPanel } from '../ExplainPanel';
import { FatalStreamError } from '../../../api/rag-stream';

// Mock the streaming module + axios client so the panel never hits
// the network. The streaming mock is what's actively exercised in
// R3 — the JSON client is exercised only on stream-failure fallback.
vi.mock('../../../api/rag-stream', async () => {
  const actual =
    await vi.importActual<typeof import('../../../api/rag-stream')>(
      '../../../api/rag-stream',
    );
  return {
    ...actual,
    streamRagQuery: vi.fn(),
  };
});

vi.mock('../../../api/client', () => ({
  ragApi: {
    query: vi.fn(),
  },
}));

import { streamRagQuery } from '../../../api/rag-stream';
import { ragApi } from '../../../api/client';

// CRITIQUE-r3.md #5 — `makeStreamScript` extracted to
// `frontend/src/test/stream-script.ts` (was duplicated here and in
// AskLibraryPage.test.tsx; one update site now).

beforeEach(() => {
  vi.clearAllMocks();
});

afterEach(() => {
  vi.clearAllMocks();
});

describe('ExplainPanel', () => {
  it('renders the collapsed Explain trigger by default and does not call the API', () => {
    renderWithProvidersAndUser(
      <ExplainPanel
        cardId={1}
        cardFront="What is attention?"
        cardBack="A mechanism..."
        paperId={42}
      />,
    );

    const toggle = screen.getByRole('button', { name: /^explain$/i });
    expect(toggle).toBeInTheDocument();
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(streamRagQuery).not.toHaveBeenCalled();
    expect(ragApi.query).not.toHaveBeenCalled();
    expect(screen.queryByTestId('explain-panel-body')).not.toBeInTheDocument();
  });

  it('streams tokens incrementally and renders citations from the terminal event', async () => {
    vi.mocked(streamRagQuery).mockImplementation(
      makeStreamScript([
        { type: 'retrieved', data: [{ chunk_id: 7, paper_id: 42, page_start: 4, page_end: 4 }] },
        { type: 'token', data: 'Multi-head ' },
        { type: 'token', data: 'attention attends jointly.' },
        {
          type: 'citations',
          data: [
            { chunk_id: 7, paper_id: 42, page: 4, quote: 'multi-head attention' },
            { chunk_id: 8, paper_id: 42, page: 5, quote: 'subspaces' },
          ],
        },
      ]),
    );

    const { user } = renderWithProvidersAndUser(
      <ExplainPanel
        cardId={1}
        cardFront="What is attention?"
        cardBack="A mechanism for weighting."
        paperId={42}
      />,
    );

    await user.click(screen.getByRole('button', { name: /^explain$/i }));

    await waitFor(() => {
      expect(streamRagQuery).toHaveBeenCalled();
    });
    const [body] = vi.mocked(streamRagQuery).mock.calls[0];
    expect(body).toEqual({
      query: 'What is attention?\nA mechanism for weighting.',
      paper_id: 42,
      top_k: 3,
    });

    expect(
      await screen.findByText(/multi-head attention attends jointly/i),
    ).toBeInTheDocument();

    // Citation chips materialize at end-of-stream.
    const chips = await screen.findAllByRole('button', { name: /^\[/ });
    expect(chips).toHaveLength(2);
    expect(chips[0]).toHaveTextContent('[p.4]');
    expect(chips[1]).toHaveTextContent('[p.5]');

    expect(screen.getByRole('button', { name: /^regenerate$/i })).toBeInTheDocument();
    // Fallback was never invoked.
    expect(ragApi.query).not.toHaveBeenCalled();
  });

  it('falls back to the JSON endpoint when the stream cannot open', async () => {
    vi.mocked(streamRagQuery).mockRejectedValueOnce(
      new FatalStreamError('RAG stream failed: 500 Server Error'),
    );
    vi.mocked(ragApi.query).mockResolvedValueOnce(
      mockAxiosResponse({
        answer: 'JSON-path answer for fallback.',
        citations: [
          { chunk_id: 7, paper_id: 42, page: 4, quote: 'q' },
        ],
      }),
    );

    const { user } = renderWithProvidersAndUser(
      <ExplainPanel
        cardId={1}
        cardFront="Q"
        cardBack="A"
        paperId={42}
      />,
    );

    await user.click(screen.getByRole('button', { name: /^explain$/i }));

    await waitFor(() => {
      expect(streamRagQuery).toHaveBeenCalled();
      expect(ragApi.query).toHaveBeenCalledWith({
        query: 'Q\nA',
        paper_id: 42,
        top_k: 3,
      });
    });

    expect(
      await screen.findByText(/json-path answer for fallback/i),
    ).toBeInTheDocument();
  });

  it('renders an error banner when the stream emits a terminal error event', async () => {
    vi.mocked(streamRagQuery).mockImplementation(
      makeStreamScript([
        { type: 'retrieved', data: [] },
        { type: 'token', data: 'partial...' },
        { type: 'error', data: 'upstream_error: overloaded_error' },
      ]),
    );

    const { user } = renderWithProvidersAndUser(
      <ExplainPanel cardId={1} cardFront="Q" cardBack="A" paperId={42} />,
    );

    await user.click(screen.getByRole('button', { name: /^explain$/i }));

    expect(
      await screen.findByText(/overloaded_error/i),
    ).toBeInTheDocument();
    // The role="alert" comes from ErrorBanner.
    expect(screen.getByRole('alert')).toBeInTheDocument();
    // The mid-stream error is not a stream-open failure, so we do NOT
    // fall back to JSON.
    expect(ragApi.query).not.toHaveBeenCalled();
    // Regenerate is still offered.
    expect(screen.getByRole('button', { name: /^regenerate$/i })).toBeInTheDocument();
  });

  it('Regenerate reissues a fresh stream call and replaces the prior answer', async () => {
    // First stream returns A; Regenerate triggers a second stream
    // returning B. The displayed answer should switch from A to B.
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

    const { user } = renderWithProvidersAndUser(
      <ExplainPanel cardId={1} cardFront="Q" cardBack="A" paperId={42} />,
    );

    await user.click(screen.getByRole('button', { name: /^explain$/i }));
    expect(await screen.findByText(/first answer/i)).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /^regenerate$/i }));

    await waitFor(() => {
      expect(streamRagQuery).toHaveBeenCalledTimes(2);
    });
    expect(await screen.findByText(/second answer/i)).toBeInTheDocument();
    expect(screen.queryByText(/first answer/i)).not.toBeInTheDocument();
  });

  it('opens a citation side panel with the quote when a chip is clicked', async () => {
    vi.mocked(streamRagQuery).mockImplementation(
      makeStreamScript([
        { type: 'retrieved', data: [] },
        { type: 'token', data: 'See chunk 7.' },
        {
          type: 'citations',
          data: [
            { chunk_id: 7, paper_id: 42, page: 4, quote: 'verbatim quote text' },
          ],
        },
      ]),
    );

    const { user } = renderWithProvidersAndUser(
      <ExplainPanel cardId={1} cardFront="Q" cardBack="A" paperId={42} />,
    );

    await user.click(screen.getByRole('button', { name: /^explain$/i }));
    const chip = await screen.findByRole('button', { name: /^\[p\.4\]$/ });
    await user.click(chip);

    const dialog = await screen.findByRole('dialog', { name: /citation details/i });
    expect(dialog).toHaveTextContent('verbatim quote text');
    expect(dialog).toHaveTextContent('Paper 42');
    expect(dialog).toHaveTextContent('page 4');

    await user.click(screen.getByRole('button', { name: /close citation panel/i }));
    expect(
      screen.queryByRole('dialog', { name: /citation details/i }),
    ).not.toBeInTheDocument();
  });

  it('uses chunk_id fallback in chip label when page is null', async () => {
    vi.mocked(streamRagQuery).mockImplementation(
      makeStreamScript([
        { type: 'retrieved', data: [] },
        { type: 'token', data: 'No page info.' },
        {
          type: 'citations',
          data: [{ chunk_id: 99, paper_id: 42, page: null, quote: 'q' }],
        },
      ]),
    );

    const { user } = renderWithProvidersAndUser(
      <ExplainPanel cardId={1} cardFront="Q" cardBack="A" paperId={42} />,
    );

    await user.click(screen.getByRole('button', { name: /^explain$/i }));
    const chip = await screen.findByRole('button', { name: /^\[c\.99\]$/ });
    expect(chip).toBeInTheDocument();
  });

  it('dismisses the citation side panel on Escape key', async () => {
    vi.mocked(streamRagQuery).mockImplementation(
      makeStreamScript([
        { type: 'retrieved', data: [] },
        { type: 'token', data: 'See chunk 7.' },
        {
          type: 'citations',
          data: [
            { chunk_id: 7, paper_id: 42, page: 4, quote: 'verbatim quote text' },
          ],
        },
      ]),
    );

    const { user } = renderWithProvidersAndUser(
      <ExplainPanel cardId={1} cardFront="Q" cardBack="A" paperId={42} />,
    );

    await user.click(screen.getByRole('button', { name: /^explain$/i }));
    const chip = await screen.findByRole('button', { name: /^\[p\.4\]$/ });
    await user.click(chip);
    expect(
      await screen.findByRole('dialog', { name: /citation details/i }),
    ).toBeInTheDocument();

    await user.keyboard('{Escape}');
    expect(
      screen.queryByRole('dialog', { name: /citation details/i }),
    ).not.toBeInTheDocument();
  });

  // CRITIQUE-r3.md #4 — streaming answer text must be inside an
  // `aria-live="polite"` region so screen-reader users hear tokens
  // arrive. A regression that drops the attribute makes the streaming
  // surface invisible to AT.
  it('wraps the streaming answer in an aria-live region', async () => {
    vi.mocked(streamRagQuery).mockImplementation(
      makeStreamScript([
        { type: 'retrieved', data: [] },
        { type: 'token', data: 'streaming answer text' },
        { type: 'citations', data: [] },
      ]),
    );

    const { user } = renderWithProvidersAndUser(
      <ExplainPanel cardId={1} cardFront="Q" cardBack="A" paperId={42} />,
    );

    await user.click(screen.getByRole('button', { name: /^explain$/i }));
    const answer = await screen.findByText(/streaming answer text/i);
    // The answer node is the live region itself.
    expect(answer).toHaveAttribute('aria-live', 'polite');
    expect(answer).toHaveAttribute('aria-atomic', 'false');
  });

  // CRITIQUE-r3.md #11 — when ExplainPanel unmounts mid-stream, the
  // cleanup useEffect must abort the in-flight stream. A regression
  // that drops the cleanup would only surface as a console warning,
  // easy to miss in CI. This test verifies the AbortSignal fires.
  it('aborts the in-flight stream when the panel unmounts', async () => {
    const abortSpy = vi.fn();
    vi.mocked(streamRagQuery).mockImplementation(
      async (_body, _handlers, signal) => {
        signal?.addEventListener('abort', abortSpy);
        // Never resolve — simulate an in-flight stream.
        await new Promise(() => {});
      },
    );

    const { user, unmount } = renderWithProvidersAndUser(
      <ExplainPanel cardId={1} cardFront="Q" cardBack="A" paperId={42} />,
    );

    await user.click(screen.getByRole('button', { name: /^explain$/i }));
    await waitFor(() => {
      expect(streamRagQuery).toHaveBeenCalled();
    });

    unmount();
    expect(abortSpy).toHaveBeenCalled();
  });
});
