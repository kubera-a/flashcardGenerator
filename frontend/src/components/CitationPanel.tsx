import { useEffect, useRef } from 'react';
import type { RAGCitation } from '../types';

// CitationPanel — shared side-panel surface for one citation.
//
// Extracted from `frontend/src/pages/review/ExplainPanel.tsx` in R3 so
// AskLibraryPage (also R3) can reuse the same passage-view chrome
// without duplicating the dismissal logic. The keyboard / outside-click
// / focus behaviour codifies the WAI-ARIA non-modal-dialog APG pattern
// (see CRITIQUE-r2.md #4 and the cycle-2 follow-up #2 / #3 — the
// behaviour migrated here verbatim).

export interface CitationPanelProps {
  citation: RAGCitation;
  onClose: () => void;
}

export function CitationPanel({ citation, onClose }: CitationPanelProps) {
  const panelRef = useRef<HTMLElement | null>(null);
  const closeBtnRef = useRef<HTMLButtonElement | null>(null);

  // Escape-key dismissal. Effect cleanup removes the listener so we
  // don't leak across CitationPanel mounts when the user opens chips
  // in quick succession.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [onClose]);

  // Outside-click dismissal. Uses `mousedown` (not `click`) so the
  // panel closes before any click target outside it fires — feels
  // snappier and avoids racing with citation-chip re-renders.
  useEffect(() => {
    const onClick = (e: MouseEvent) => {
      const node = panelRef.current;
      if (!node) return;
      if (e.target instanceof Node && !node.contains(e.target)) {
        onClose();
      }
    };
    document.addEventListener('mousedown', onClick);
    return () => document.removeEventListener('mousedown', onClick);
  }, [onClose]);

  // Focus the close button on mount AND when the user switches to a
  // different citation while the panel is still mounted. Depending on
  // `citation` re-runs the effect on every chip change. See
  // CRITIQUE-r2-cycle2.md #2.
  useEffect(() => {
    closeBtnRef.current?.focus();
  }, [citation]);

  return (
    <aside
      ref={panelRef}
      className="citation-panel"
      role="dialog"
      aria-label="Citation details"
    >
      <header className="citation-panel__header">
        <span className="citation-panel__meta">
          Paper {citation.paper_id}
          {citation.page !== null && citation.page !== undefined
            ? ` · page ${citation.page}`
            : ''}
        </span>
        <button
          ref={closeBtnRef}
          type="button"
          className="citation-panel__close"
          onClick={onClose}
          aria-label="Close citation panel"
        >
          &times;
        </button>
      </header>
      <blockquote className="citation-panel__quote">
        {citation.quote || 'No quote provided.'}
      </blockquote>
      <a
        className="citation-panel__link"
        href="/library"
        // R3 ships the streaming surface but not PaperDetailPage; until
        // then we link to /library. The chunk_id query param is a hint
        // a future detail page can use to scroll to the cited passage.
      >
        Open in library
      </a>
    </aside>
  );
}
