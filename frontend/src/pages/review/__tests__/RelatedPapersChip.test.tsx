import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import {
  renderWithProvidersAndUser,
  mockAxiosResponse,
} from '../../../test/render-with-providers';
import { RelatedPapersChip } from '../RelatedPapersChip';

// Mock the papers API surface — RelatedPapersChip only uses
// `papersApi.findRelated`. The mock factory returns a Jest-style
// mock so each test can `mockResolvedValueOnce` / `mockRejectedValueOnce`.
vi.mock('../../../api/client', async () => {
  const actual = await vi.importActual<typeof import('../../../api/client')>(
    '../../../api/client',
  );
  return {
    ...actual,
    papersApi: {
      ...actual.papersApi,
      findRelated: vi.fn(),
    },
  };
});

import { papersApi } from '../../../api/client';

beforeEach(() => {
  vi.clearAllMocks();
});

afterEach(() => {
  vi.clearAllMocks();
});

describe('RelatedPapersChip', () => {
  it('renders the collapsed trigger and does not call the API', () => {
    renderWithProvidersAndUser(
      <RelatedPapersChip
        cardFront="What is attention?"
        cardBack="A weighting mechanism."
      />,
    );

    const toggle = screen.getByRole('button', { name: /^find related papers$/i });
    expect(toggle).toBeInTheDocument();
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(papersApi.findRelated).not.toHaveBeenCalled();
    expect(
      screen.queryByTestId('related-papers-popover'),
    ).not.toBeInTheDocument();
  });

  it('opens the popover and fires the mutation on first click', async () => {
    vi.mocked(papersApi.findRelated).mockResolvedValueOnce(
      mockAxiosResponse({
        items: [
          {
            paper_id: 42,
            title: 'Attention Is All You Need',
            authors: 'Vaswani et al.',
            year: 2017,
            score: 1.23,
            best_chunk_id: 7,
            page_start: 1,
            snippet: 'Multi-head attention...',
          },
          {
            paper_id: 99,
            title: 'BERT: Pre-training',
            authors: 'Devlin et al.',
            year: 2018,
            score: 0.95,
            best_chunk_id: 12,
            page_start: 3,
            snippet: 'Bidirectional transformer...',
          },
        ],
      }),
    );

    const { user } = renderWithProvidersAndUser(
      <RelatedPapersChip
        cardFront="What is multi-head attention?"
        cardBack="Heads attend to different subspaces."
      />,
    );

    await user.click(
      screen.getByRole('button', { name: /^find related papers$/i }),
    );

    await waitFor(() => {
      expect(papersApi.findRelated).toHaveBeenCalledWith({
        query:
          'What is multi-head attention?\nHeads attend to different subspaces.',
        top_k: 3,
      });
    });

    // Popover renders.
    expect(
      await screen.findByTestId('related-papers-popover'),
    ).toBeInTheDocument();

    // Both papers render with title + score + link.
    const item42 = await screen.findByTestId('related-paper-42');
    expect(item42).toHaveTextContent('Attention Is All You Need');
    expect(item42).toHaveTextContent('Vaswani et al.');
    expect(item42).toHaveTextContent('2017');
    expect(item42).toHaveTextContent('1.23');
    // The title is a link to /library/:id.
    const link42 = within(item42).getByRole('link', {
      name: /attention is all you need/i,
    });
    expect(link42).toHaveAttribute('href', '/library/42');

    const item99 = screen.getByTestId('related-paper-99');
    expect(item99).toHaveTextContent('BERT: Pre-training');

    // Snippet is rendered.
    expect(item42).toHaveTextContent('Multi-head attention');
  });

  it('renders an empty state when the API returns no items', async () => {
    vi.mocked(papersApi.findRelated).mockResolvedValueOnce(
      mockAxiosResponse({ items: [] }),
    );

    const { user } = renderWithProvidersAndUser(
      <RelatedPapersChip cardFront="Q" cardBack="A" />,
    );

    await user.click(
      screen.getByRole('button', { name: /^find related papers$/i }),
    );

    expect(
      await screen.findByText(/no related papers found/i),
    ).toBeInTheDocument();
  });

  it('renders an ErrorBanner + Try-again button on API failure', async () => {
    vi.mocked(papersApi.findRelated).mockRejectedValueOnce(
      new Error('Network error'),
    );

    const { user } = renderWithProvidersAndUser(
      <RelatedPapersChip cardFront="Q" cardBack="A" />,
    );

    await user.click(
      screen.getByRole('button', { name: /^find related papers$/i }),
    );

    // ErrorBanner role="alert" carries the error message.
    expect(await screen.findByRole('alert')).toBeInTheDocument();
    expect(screen.getByText(/network error/i)).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: /^try again$/i }),
    ).toBeInTheDocument();
  });

  it('Try Again refires the mutation', async () => {
    vi.mocked(papersApi.findRelated)
      .mockRejectedValueOnce(new Error('first failure'))
      .mockResolvedValueOnce(
        mockAxiosResponse({
          items: [
            {
              paper_id: 1,
              title: 'Recovered',
              authors: null,
              year: null,
              score: 0.5,
              best_chunk_id: 1,
              page_start: null,
              snippet: 'recovered after retry',
            },
          ],
        }),
      );

    const { user } = renderWithProvidersAndUser(
      <RelatedPapersChip cardFront="Q" cardBack="A" />,
    );

    await user.click(
      screen.getByRole('button', { name: /^find related papers$/i }),
    );

    await screen.findByRole('alert');
    await user.click(screen.getByRole('button', { name: /^try again$/i }));

    await waitFor(() => {
      expect(papersApi.findRelated).toHaveBeenCalledTimes(2);
    });
    // The title text "Recovered" appears in the rendered item; using
    // findByRole on the link disambiguates from the snippet "recovered
    // after retry" which is in a <p>, not a link.
    expect(
      await screen.findByRole('link', { name: /^recovered$/i }),
    ).toBeInTheDocument();
  });

  it('toggle button collapses the popover on second click', async () => {
    vi.mocked(papersApi.findRelated).mockResolvedValueOnce(
      mockAxiosResponse({
        items: [
          {
            paper_id: 1,
            title: 'P',
            authors: null,
            year: null,
            score: 0.1,
            best_chunk_id: 1,
            page_start: null,
            snippet: 's',
          },
        ],
      }),
    );

    const { user } = renderWithProvidersAndUser(
      <RelatedPapersChip cardFront="Q" cardBack="A" />,
    );

    const toggle = screen.getByRole('button', { name: /^find related papers$/i });
    await user.click(toggle);
    expect(
      await screen.findByTestId('related-papers-popover'),
    ).toBeInTheDocument();

    // Click again — popover hides; aria-expanded flips.
    await user.click(
      screen.getByRole('button', { name: /^hide related papers$/i }),
    );
    expect(
      screen.queryByTestId('related-papers-popover'),
    ).not.toBeInTheDocument();
  });
});

// Helper — RTL's `within` for scoping queries to an item card.
import { within } from '@testing-library/react';
