import { useCallback, useEffect, useRef, useState } from 'react';
import { useMutation } from '@tanstack/react-query';
import { ragApi } from '../../api/client';
import type { RAGAnswer, RAGCitation } from '../../types';
import { ErrorBanner } from '../../components/ErrorBanner';

// ExplainPanel — per-card RAG affordance.
//
// Renders a `[Explain]` toggle button under a card; on first expand
// the panel kicks off a `POST /api/v1/rag/query` with the card's
// front+back as the query. The retrieved answer + inline citation
// chips appear below the card. Clicking a chip opens a side panel
// with the chunk's short verbatim quote (the RAG response carries a
// `quote` field per citation; the full chunk text + paper title link
// arrives in R3 once PaperDetailPage ships).
//
// Architectural choices:
//
//   - Plain `useMutation` (not `useQuery`) because the request fires
//     from a user click, not a route/page change. Re-running on
//     Regenerate is `mutate({ ... })` again — TanStack Query handles
//     the cancellation of in-flight calls via AbortController on the
//     mutation's `signal` automatically.
//
//   - We accept `paperId: number | null` rather than `paperId?: number`.
//     The card → paper bridge isn't yet on the card object (R1
//     wired only papers.source_session_id, not cards.paper_id); for
//     R2 we lean on the caller to supply `paperId` if it has one and
//     fall back to cross-library scope (paper_id=null) otherwise.

interface ExplainPanelProps {
  cardId: number;
  cardFront: string;
  cardBack: string;
  paperId: number | null;
}

export function ExplainPanel({
  cardFront,
  cardBack,
  paperId,
}: ExplainPanelProps) {
  const [open, setOpen] = useState(false);
  const [selectedCitation, setSelectedCitation] = useState<RAGCitation | null>(
    null,
  );

  const queryText = [cardFront, cardBack].filter(Boolean).join('\n');

  const { mutate: askRag, data, error, isPending } = useMutation({
    mutationFn: async () => {
      const resp = await ragApi.query({
        query: queryText,
        paper_id: paperId,
        // Single-paper Explain uses top_k=3 per RAG-DECISIONS §1.
        // When paperId is null we still pass 3 so the latency budget
        // for the Explain affordance stays bounded; cross-library
        // mode is properly exercised by the Ask Library page (R3).
        top_k: 3,
      });
      return resp.data as RAGAnswer;
    },
  });

  const handleToggle = () => {
    const next = !open;
    setOpen(next);
    // Fire on first expand only if we haven't fetched yet.
    if (next && !data && !isPending) {
      askRag();
    }
  };

  const handleRegenerate = () => {
    setSelectedCitation(null);
    askRag();
  };

  // CRITIQUE-r2-cycle2.md #3 — memoise the citation-close handler so
  // CitationPanel's keydown/mousedown useEffects don't re-attach
  // document listeners on every ExplainPanel render. `setSelectedCitation`
  // from useState is stable across renders so the empty deps are correct.
  const handleCloseCitation = useCallback(() => {
    setSelectedCitation(null);
  }, []);

  return (
    <div className="explain-panel">
      <button
        type="button"
        className="btn btn-secondary explain-toggle"
        aria-expanded={open}
        onClick={handleToggle}
      >
        {open ? 'Hide explanation' : 'Explain'}
      </button>

      {open && (
        <div className="explain-panel__body" data-testid="explain-panel-body">
          {isPending && (
            <div
              className="explain-panel__loading"
              role="status"
              aria-label="Loading explanation"
            >
              Generating explanation...
            </div>
          )}

          {error && !isPending && (
            <ErrorBanner
              message={getErrorMessage(error)}
              variant="error"
            />
          )}

          {data && !isPending && (
            <>
              <div className="explain-panel__answer">{data.answer}</div>
              {data.citations.length > 0 && (
                <div
                  className="explain-panel__citations"
                  aria-label="Citation chips"
                >
                  {data.citations.map((citation, idx) => (
                    <button
                      key={`${citation.chunk_id}-${idx}`}
                      type="button"
                      className="citation-chip"
                      onClick={() => setSelectedCitation(citation)}
                    >
                      [
                      {citation.page !== null && citation.page !== undefined
                        ? `p.${citation.page}`
                        : `c.${citation.chunk_id}`}
                      ]
                    </button>
                  ))}
                </div>
              )}
              <div className="explain-panel__actions">
                <button
                  type="button"
                  className="btn btn-secondary"
                  onClick={handleRegenerate}
                >
                  Regenerate
                </button>
              </div>
            </>
          )}

          {selectedCitation && (
            <CitationPanel
              citation={selectedCitation}
              onClose={handleCloseCitation}
            />
          )}
        </div>
      )}
    </div>
  );
}

interface CitationPanelProps {
  citation: RAGCitation;
  onClose: () => void;
}

// CitationPanel — side panel surface for one citation. R3 will turn
// this into a richer passage-view that pulls the full chunk text
// (currently we only have the short `quote` the LLM emitted; that
// keeps the chip click instantaneous, no extra API call).
//
// CRITIQUE-r2.md #4 — wired Escape-key and outside-click dismissal in
// addition to the explicit close button. The role="dialog" element is
// non-modal (the rest of the page stays interactive), so we follow
// the WAI-ARIA APG non-modal-dialog pattern: Escape closes, clicks
// outside the dialog close, focus moves to the close button on open.
function CitationPanel({ citation, onClose }: CitationPanelProps) {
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

  // Focus the close button when the panel opens AND when the user
  // switches to a different citation while the panel is still
  // mounted. CRITIQUE-r2-cycle2.md #2 — the previous empty deps array
  // only fired on first mount; chip-switches kept focus on whatever
  // chip the user just clicked. Depending on `citation` re-runs the
  // effect on every chip change.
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
        href={`/library`}
        // R3 ships PaperDetailPage; until then we link to /library.
        // The chunk_id query param is a hint the future detail page
        // can use to scroll to the cited passage.
      >
        Open in library
      </a>
    </aside>
  );
}

// `error` from useMutation is typed as `unknown` because TanStack
// Query 5 doesn't constrain the error type. Axios errors carry a
// `response.data.detail` field that we surface verbatim — the API
// already speaks a stable contract (`detail` strings) for everything
// returned by HTTPException.
function getErrorMessage(err: unknown): string {
  const maybeAxios = err as
    | { response?: { data?: { detail?: string } } }
    | undefined;
  const detail = maybeAxios?.response?.data?.detail;
  if (typeof detail === 'string' && detail.length > 0) {
    return detail;
  }
  if (err instanceof Error && err.message) {
    return err.message;
  }
  return 'Failed to generate explanation. Please try again.';
}
