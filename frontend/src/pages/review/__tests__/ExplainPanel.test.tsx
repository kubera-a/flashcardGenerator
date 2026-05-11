import { afterEach, describe, expect, it, vi } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import { renderWithProvidersAndUser, mockAxiosResponse } from '../../../test/render-with-providers';
import { ExplainPanel } from '../ExplainPanel';

// Mock the api client so the panel never actually hits the network.
vi.mock('../../../api/client', () => ({
  ragApi: {
    query: vi.fn(),
  },
}));

import { ragApi } from '../../../api/client';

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
    expect(ragApi.query).not.toHaveBeenCalled();
    // Body is collapsed.
    expect(screen.queryByTestId('explain-panel-body')).not.toBeInTheDocument();
  });

  it('expands on click, calls ragApi.query with the card front+back, and renders the answer + citations', async () => {
    vi.mocked(ragApi.query).mockResolvedValueOnce(
      mockAxiosResponse({
        answer: 'Multi-head attention attends jointly to different subspaces.',
        citations: [
          { chunk_id: 7, paper_id: 42, page: 4, quote: 'multi-head attention' },
          { chunk_id: 8, paper_id: 42, page: 5, quote: 'subspaces' },
        ],
      }),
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

    // The API call fires with the right payload.
    await waitFor(() => {
      expect(ragApi.query).toHaveBeenCalledWith({
        query: 'What is attention?\nA mechanism for weighting.',
        paper_id: 42,
        top_k: 3,
      });
    });

    // Loading state then answer.
    expect(
      await screen.findByText(/multi-head attention attends jointly/i),
    ).toBeInTheDocument();

    // Citation chips render. The label uses `p.{page}` when page is known.
    const chips = screen.getAllByRole('button', { name: /^\[/ });
    expect(chips).toHaveLength(2);
    expect(chips[0]).toHaveTextContent('[p.4]');
    expect(chips[1]).toHaveTextContent('[p.5]');

    // Regenerate button is present after a successful fetch.
    expect(screen.getByRole('button', { name: /^regenerate$/i })).toBeInTheDocument();

    // aria-expanded flips on the toggle.
    expect(screen.getByRole('button', { name: /hide explanation/i })).toHaveAttribute(
      'aria-expanded',
      'true',
    );
  });

  it('renders an error banner when ragApi.query rejects', async () => {
    vi.mocked(ragApi.query).mockRejectedValueOnce({
      response: { data: { detail: 'Upstream LLM hallucinated' } },
    });

    const { user } = renderWithProvidersAndUser(
      <ExplainPanel
        cardId={1}
        cardFront="Q"
        cardBack="A"
        paperId={42}
      />,
    );

    await user.click(screen.getByRole('button', { name: /^explain$/i }));

    expect(
      await screen.findByText(/upstream llm hallucinated/i),
    ).toBeInTheDocument();
    // The role="alert" comes from ErrorBanner with variant='error'.
    expect(screen.getByRole('alert')).toBeInTheDocument();
  });

  it('opens a citation side panel with the quote when a chip is clicked', async () => {
    vi.mocked(ragApi.query).mockResolvedValueOnce(
      mockAxiosResponse({
        answer: 'See chunk 7.',
        citations: [
          { chunk_id: 7, paper_id: 42, page: 4, quote: 'verbatim quote text' },
        ],
      }),
    );

    const { user } = renderWithProvidersAndUser(
      <ExplainPanel cardId={1} cardFront="Q" cardBack="A" paperId={42} />,
    );

    await user.click(screen.getByRole('button', { name: /^explain$/i }));
    const chip = await screen.findByRole('button', { name: /^\[p\.4\]$/ });
    await user.click(chip);

    // Side panel renders the quote and the paper/page meta.
    const dialog = await screen.findByRole('dialog', { name: /citation details/i });
    expect(dialog).toHaveTextContent('verbatim quote text');
    expect(dialog).toHaveTextContent('Paper 42');
    expect(dialog).toHaveTextContent('page 4');

    // Close button dismisses it.
    await user.click(screen.getByRole('button', { name: /close citation panel/i }));
    expect(
      screen.queryByRole('dialog', { name: /citation details/i }),
    ).not.toBeInTheDocument();
  });

  it('uses chunk_id fallback in chip label when page is null', async () => {
    vi.mocked(ragApi.query).mockResolvedValueOnce(
      mockAxiosResponse({
        answer: 'No page info.',
        citations: [
          { chunk_id: 99, paper_id: 42, page: null, quote: 'q' },
        ],
      }),
    );

    const { user } = renderWithProvidersAndUser(
      <ExplainPanel cardId={1} cardFront="Q" cardBack="A" paperId={42} />,
    );

    await user.click(screen.getByRole('button', { name: /^explain$/i }));
    const chip = await screen.findByRole('button', { name: /^\[c\.99\]$/ });
    expect(chip).toBeInTheDocument();
  });

  // CRITIQUE-r2.md #4 — Escape dismisses the CitationPanel.
  it('dismisses the citation side panel on Escape key', async () => {
    vi.mocked(ragApi.query).mockResolvedValueOnce(
      mockAxiosResponse({
        answer: 'See chunk 7.',
        citations: [
          { chunk_id: 7, paper_id: 42, page: 4, quote: 'verbatim quote text' },
        ],
      }),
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

    // Escape closes the panel.
    await user.keyboard('{Escape}');
    expect(
      screen.queryByRole('dialog', { name: /citation details/i }),
    ).not.toBeInTheDocument();
  });
});
