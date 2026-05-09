import { describe, expect, it, vi } from 'vitest';
import { screen } from '@testing-library/react';
import { renderWithProvidersAndUser } from '../../../test/render-with-providers';
import { CardList } from '../CardList';
import type { Card } from '../../../types';

// Cycle 1 Finding #11 — CardList was untouched by M7's tests. Pin: list
// iteration (one CardEditor per card), filter dropdown wiring, empty-state,
// loading-state. Doesn't try to test CardEditor itself — that's covered
// separately in CardEditor.test.tsx.

function makeCard(overrides: Partial<Card>): Card {
  return {
    id: 1,
    session_id: 1,
    front: 'q',
    back: 'a',
    tags: [],
    status: 'pending',
    original_front: null,
    original_back: null,
    chunk_index: 0,
    created_at: '2026-05-09T00:00:00Z',
    reviewed_at: null,
    images: [],
    ...overrides,
  };
}

const noopCallbacks = {
  onApprove: vi.fn(),
  onReject: vi.fn(),
  onEdit: vi.fn(),
  onAutoCorrect: vi.fn(),
};

describe('CardList', () => {
  it('renders one CardEditor block per card (asserted via per-card status indicators)', () => {
    const cards = [
      makeCard({ id: 1, front: 'card-one' }),
      makeCard({ id: 2, front: 'card-two' }),
      makeCard({ id: 3, front: 'card-three' }),
    ];
    renderWithProvidersAndUser(
      <CardList
        cards={cards}
        cardsLoading={false}
        sessionId={1}
        filter="all"
        onFilterChange={vi.fn()}
        {...noopCallbacks}
      />,
    );

    // Each CardEditor renders the card's front text.
    expect(screen.getByText(/card-one/)).toBeInTheDocument();
    expect(screen.getByText(/card-two/)).toBeInTheDocument();
    expect(screen.getByText(/card-three/)).toBeInTheDocument();
  });

  it('fires onFilterChange with the new value when the filter dropdown changes', async () => {
    const onFilterChange = vi.fn();
    const { user } = renderWithProvidersAndUser(
      <CardList
        cards={[]}
        cardsLoading={false}
        sessionId={1}
        filter="all"
        onFilterChange={onFilterChange}
        {...noopCallbacks}
      />,
    );

    await user.selectOptions(screen.getByRole('combobox'), 'pending');
    expect(onFilterChange).toHaveBeenCalledWith('pending');
  });

  it('shows the empty state when cards is an empty array', () => {
    renderWithProvidersAndUser(
      <CardList
        cards={[]}
        cardsLoading={false}
        sessionId={1}
        filter="all"
        onFilterChange={vi.fn()}
        {...noopCallbacks}
      />,
    );

    expect(screen.getByText(/no cards match the current filter/i)).toBeInTheDocument();
  });

  it('shows the loading state when cardsLoading is true', () => {
    renderWithProvidersAndUser(
      <CardList
        cards={undefined}
        cardsLoading
        sessionId={1}
        filter="all"
        onFilterChange={vi.fn()}
        {...noopCallbacks}
      />,
    );

    expect(screen.getByText(/loading cards/i)).toBeInTheDocument();
  });
});
