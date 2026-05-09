import { describe, expect, it, vi } from 'vitest';
import { screen } from '@testing-library/react';
import { renderWithProvidersAndUser } from '../../../test/render-with-providers';
import { CardEditor } from '../CardEditor';
import type { Card } from '../../../types';

// Smoke test for the CardEditor sub-component split out of ReviewPage in M7.
// Renders a pending card and asserts the action callbacks fire — the goal is
// catching regressions in the split, not exhaustively re-testing every UI
// branch, so we cover one happy path per primary action.

function makePendingCard(overrides: Partial<Card> = {}): Card {
  return {
    id: 42,
    session_id: 1,
    front: 'What is the capital of France?',
    back: 'Paris',
    tags: ['geography'],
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

describe('CardEditor', () => {
  it('renders front, back, and tags for a pending card and shows the three primary actions', () => {
    const card = makePendingCard();
    renderWithProvidersAndUser(
      <CardEditor
        card={card}
        sessionId={1}
        onApprove={vi.fn()}
        onReject={vi.fn()}
        onEdit={vi.fn()}
        onAutoCorrect={vi.fn()}
      />,
    );

    expect(screen.getByText(/What is the capital of France/)).toBeInTheDocument();
    expect(screen.getByText('Paris')).toBeInTheDocument();
    expect(screen.getByText('geography')).toBeInTheDocument();

    // pending status -> Approve / Reject / Edit
    expect(screen.getByRole('button', { name: /^approve$/i })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /^reject$/i })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /^edit$/i })).toBeInTheDocument();
  });

  it('invokes onApprove with the card id when the Approve button is clicked', async () => {
    const card = makePendingCard();
    const onApprove = vi.fn();
    const { user } = renderWithProvidersAndUser(
      <CardEditor
        card={card}
        sessionId={1}
        onApprove={onApprove}
        onReject={vi.fn()}
        onEdit={vi.fn()}
        onAutoCorrect={vi.fn()}
      />,
    );

    await user.click(screen.getByRole('button', { name: /^approve$/i }));
    expect(onApprove).toHaveBeenCalledWith(42);
  });

  it('opens the edit form when Edit is clicked and submits new front/back via onEdit', async () => {
    const card = makePendingCard();
    const onEdit = vi.fn();
    const { user } = renderWithProvidersAndUser(
      <CardEditor
        card={card}
        sessionId={1}
        onApprove={vi.fn()}
        onReject={vi.fn()}
        onEdit={onEdit}
        onAutoCorrect={vi.fn()}
      />,
    );

    await user.click(screen.getByRole('button', { name: /^edit$/i }));

    // Edit form should be visible now
    const frontTextarea = screen.getByLabelText(/question/i);
    const backTextarea = screen.getByLabelText(/answer/i);

    await user.clear(frontTextarea);
    await user.type(frontTextarea, 'Updated Q');
    await user.clear(backTextarea);
    await user.type(backTextarea, 'Updated A');
    await user.click(screen.getByRole('button', { name: /^save$/i }));

    expect(onEdit).toHaveBeenCalledWith(42, 'Updated Q', 'Updated A');
  });
});
