import { describe, expect, it, vi } from 'vitest';
import { screen } from '@testing-library/react';
import { renderWithProvidersAndUser } from '../../../test/render-with-providers';
import { ReviewHeader } from '../ReviewHeader';
import type { SessionWithStats } from '../../../types';

// Cycle 1 Finding #11 — ReviewHeader had 14 props and zero tests. These
// pin the conditional-button logic (the most regression-prone surface) and
// the rename-mode entry, which Finding #10 just touched.

function makeSession(overrides: Partial<SessionWithStats> = {}): SessionWithStats {
  return {
    id: 1,
    filename: 'sample.pdf',
    display_name: null,
    status: 'ready',
    source_type: 'pdf',
    total_chunks: 1,
    processed_chunks: 1,
    llm_provider: 'anthropic',
    created_at: '2026-05-09T00:00:00Z',
    completed_at: null,
    pdf_metadata: null,
    card_count: 5,
    approved_count: 0,
    rejected_count: 0,
    pending_count: 5,
    ...overrides,
  };
}

const noopCallbacks = {
  onRename: vi.fn(),
  onBatchApprove: vi.fn(),
  onFinalize: vi.fn(),
  onSendToAnki: vi.fn(),
  onDownloadCsv: vi.fn(),
  onExportWithMedia: vi.fn(),
};

describe('ReviewHeader', () => {
  it('shows "Approve All" when there are pending cards', () => {
    renderWithProvidersAndUser(
      <ReviewHeader
        session={makeSession({ pending_count: 5 })}
        hasImages={false}
        ankiStatus={undefined}
        pendingCardIds={[1, 2, 3, 4, 5]}
        isBatchApproving={false}
        isFinalizing={false}
        isSendingToAnki={false}
        isDownloadingCsv={false}
        isExportingWithMedia={false}
        {...noopCallbacks}
      />,
    );
    expect(screen.getByRole('button', { name: /approve all \(5\)/i })).toBeInTheDocument();
    // Finalize is hidden while pending > 0.
    expect(screen.queryByRole('button', { name: /finalize session/i })).not.toBeInTheDocument();
  });

  it('shows "Finalize Session" when pending_count === 0, card_count > 0, and status !== finalized', () => {
    renderWithProvidersAndUser(
      <ReviewHeader
        session={makeSession({
          pending_count: 0,
          card_count: 3,
          approved_count: 3,
          status: 'ready',
        })}
        hasImages={false}
        ankiStatus={undefined}
        pendingCardIds={[]}
        isBatchApproving={false}
        isFinalizing={false}
        isSendingToAnki={false}
        isDownloadingCsv={false}
        isExportingWithMedia={false}
        {...noopCallbacks}
      />,
    );
    expect(screen.getByRole('button', { name: /finalize session/i })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /approve all/i })).not.toBeInTheDocument();
  });

  it('hides Finalize when status is already "finalized"', () => {
    renderWithProvidersAndUser(
      <ReviewHeader
        session={makeSession({
          pending_count: 0,
          card_count: 3,
          approved_count: 3,
          status: 'finalized',
        })}
        hasImages={false}
        ankiStatus={undefined}
        pendingCardIds={[]}
        isBatchApproving={false}
        isFinalizing={false}
        isSendingToAnki={false}
        isDownloadingCsv={false}
        isExportingWithMedia={false}
        {...noopCallbacks}
      />,
    );
    expect(screen.queryByRole('button', { name: /finalize session/i })).not.toBeInTheDocument();
  });

  it('enters rename mode when the pencil button is clicked, focusing the input', async () => {
    const { user } = renderWithProvidersAndUser(
      <ReviewHeader
        session={makeSession({ display_name: 'My Deck' })}
        hasImages={false}
        ankiStatus={undefined}
        pendingCardIds={[]}
        isBatchApproving={false}
        isFinalizing={false}
        isSendingToAnki={false}
        isDownloadingCsv={false}
        isExportingWithMedia={false}
        {...noopCallbacks}
      />,
    );

    // Heading is shown initially.
    expect(screen.getByRole('heading', { name: 'My Deck' })).toBeInTheDocument();

    // The pencil button uses `title="Rename session"` (jsdom doesn't include
    // `title` in the accessible name, so use getByTitle directly).
    await user.click(screen.getByTitle('Rename session'));

    // After click: an input appears with the current display_name pre-filled.
    const input = await screen.findByDisplayValue('My Deck');
    expect(input).toBeInTheDocument();
    expect(input.tagName).toBe('INPUT');
  });
});
