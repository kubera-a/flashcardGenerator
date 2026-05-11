import { useCallback, useEffect, useId, useRef, useState } from 'react';
import { useMutation } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import axios from 'axios';
import { papersApi, type RelatedPapersBody } from '../../api/client';
import { getErrorMessage } from '../../api/errors';
import { TOP_K_RELATED_PAPERS } from '../../api/rag-config';
import type { RelatedPaperItem, RelatedPapersResponse } from '../../types';
import { ErrorBanner } from '../../components/ErrorBanner';

// RelatedPapersChip — R4 per-card affordance for "Find related papers".
//
// Surface: a button next to ExplainPanel that, when clicked, calls
// POST /papers/related with `{query: card.front + "\n" + card.back,
// top_k: 3}`. Results render in a popover below the button.
//
// Why useMutation (not useQuery): the call is user-initiated and
// imperative — the button is the trigger, not the card mount. Mutation
// semantics also disable the auto-retry/refetch behaviours that don't
// make sense for an RPC-shaped call.
//
// Why no streaming: the response is small (top-3 papers, a few hundred
// bytes), latency is dominated by the embed+retrieval round-trip, and
// TTFT optimization adds no perceived value when the whole payload
// arrives in < 1s. We chose JSON to keep the surface small and the
// failure modes legible.
//
// CRITIQUE-r4 #3 — AbortSignal threading. Without this, an unmount
// mid-request (user navigates to next card while related is loading)
// leaked the fetch. The unmount cleanup now aborts the in-flight
// axios call. Cancellation is surfaced as axios `CanceledError`, which
// we swallow in the mutationFn so React Query doesn't render an
// "request aborted" error on an already-unmounted component.
//
// CRITIQUE-r4 #6 — dismissal parity with CitationPanel. Escape closes
// the popover; outside-click closes the popover; the trigger exposes
// `aria-controls` pointing at the popover region's id.

interface RelatedPapersChipProps {
  /** Card front text — concatenated with cardBack as the retrieval query. */
  cardFront: string;
  /** Card back text. */
  cardBack: string;
}

export function RelatedPapersChip({
  cardFront,
  cardBack,
}: RelatedPapersChipProps) {
  const [open, setOpen] = useState(false);
  const abortRef = useRef<AbortController | null>(null);
  const popoverRef = useRef<HTMLDivElement | null>(null);
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  // Stable id for the popover region so the trigger's `aria-controls`
  // can target it. useId is React-recommended for SSR-safe ids.
  const popoverId = `related-papers-popover-${useId()}`;

  const queryText = [cardFront, cardBack].filter(Boolean).join('\n');

  const mutation = useMutation<RelatedPapersResponse, Error, RelatedPapersBody>({
    mutationFn: async (body) => {
      // CRITIQUE-r4 #3 — cancel any previous in-flight request before
      // starting a new one; record this run's controller so the
      // unmount effect can abort it.
      abortRef.current?.abort();
      const ac = new AbortController();
      abortRef.current = ac;
      try {
        const resp = await papersApi.findRelated(body, ac.signal);
        return resp.data as RelatedPapersResponse;
      } catch (err) {
        // Surface cancellation as a recognisable rejection so React
        // Query parks the mutation in `error` state — but the caller's
        // unmount effect means there's no component left to render the
        // banner. We rethrow rather than swallow so the mutation state
        // is honest about not completing.
        if (axios.isCancel(err)) {
          throw err;
        }
        throw err;
      } finally {
        if (abortRef.current === ac) {
          abortRef.current = null;
        }
      }
    },
  });

  const handleToggle = useCallback(() => {
    const next = !open;
    setOpen(next);
    // Fire on first expand only — don't re-fetch on collapse-then-reopen.
    // If the card text changed the user can click Retry.
    if (next && mutation.isIdle) {
      mutation.mutate({
        query: queryText,
        top_k: TOP_K_RELATED_PAPERS,
      });
    }
  }, [open, mutation, queryText]);

  const handleRetry = useCallback(() => {
    mutation.mutate({
      query: queryText,
      top_k: TOP_K_RELATED_PAPERS,
    });
  }, [mutation, queryText]);

  // CRITIQUE-r4 #3 — abort the in-flight axios call on unmount. Without
  // this guard, navigating away from a card mid-request silently
  // continued the fetch (wasted bandwidth + state-on-unmounted-component
  // warning under React's strict mode).
  useEffect(() => {
    return () => {
      abortRef.current?.abort();
      abortRef.current = null;
    };
  }, []);

  // CRITIQUE-r4 #6 — Escape-key + outside-click dismissal, mirroring
  // the CitationPanel pattern. Listeners are only attached while the
  // popover is open so we don't leak document-level handlers across
  // every card in the review list.
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setOpen(false);
        // Return focus to the trigger when closing via keyboard so the
        // user's tab order is preserved.
        triggerRef.current?.focus();
      }
    };
    const onMouseDown = (e: MouseEvent) => {
      const popover = popoverRef.current;
      const trigger = triggerRef.current;
      if (!popover) return;
      if (!(e.target instanceof Node)) return;
      // Click on the trigger itself is handled by handleToggle; don't
      // double-close.
      if (trigger && trigger.contains(e.target)) return;
      if (!popover.contains(e.target)) {
        setOpen(false);
      }
    };
    document.addEventListener('keydown', onKey);
    document.addEventListener('mousedown', onMouseDown);
    return () => {
      document.removeEventListener('keydown', onKey);
      document.removeEventListener('mousedown', onMouseDown);
    };
  }, [open]);

  const items: RelatedPaperItem[] = mutation.data?.items ?? [];

  return (
    <div className="related-papers-chip">
      <button
        ref={triggerRef}
        type="button"
        className="btn btn-secondary related-papers-toggle"
        aria-expanded={open}
        aria-controls={popoverId}
        onClick={handleToggle}
      >
        {open ? 'Hide related papers' : 'Find related papers'}
      </button>

      {open && (
        <div
          id={popoverId}
          ref={popoverRef}
          className="related-papers-chip__popover"
          role="region"
          aria-label="Related papers"
          data-testid="related-papers-popover"
        >
          {mutation.isPending && (
            <div
              className="related-papers-chip__loading"
              role="status"
              aria-label="Loading related papers"
            >
              Searching your library…
            </div>
          )}

          {mutation.isError && (
            <>
              <ErrorBanner
                message={getErrorMessage(
                  mutation.error,
                  'Failed to find related papers. Please try again.',
                )}
                variant="error"
              />
              <button
                type="button"
                className="btn btn-secondary"
                onClick={handleRetry}
              >
                Try again
              </button>
            </>
          )}

          {mutation.isSuccess && items.length === 0 && (
            <p className="related-papers-chip__empty">
              No related papers found in your library.
            </p>
          )}

          {mutation.isSuccess && items.length > 0 && (
            <ol
              className="related-papers-chip__list"
              aria-label="Related papers"
            >
              {items.map((item) => (
                <li
                  key={item.paper_id}
                  className="related-papers-chip__item"
                  data-testid={`related-paper-${item.paper_id}`}
                >
                  <Link
                    to={`/library/${item.paper_id}`}
                    className="related-papers-chip__title"
                  >
                    {item.title}
                  </Link>
                  <div className="related-papers-chip__meta">
                    {item.authors && (
                      <span className="related-papers-chip__authors">
                        {item.authors}
                      </span>
                    )}
                    {item.year !== null && item.year !== undefined && (
                      <span className="related-papers-chip__year">
                        {' '}
                        ({item.year})
                      </span>
                    )}
                    <span
                      className="related-papers-chip__score"
                      aria-label="Relevance score"
                    >
                      {' · score '}
                      {item.score.toFixed(2)}
                    </span>
                  </div>
                  {item.snippet && (
                    <p className="related-papers-chip__snippet">
                      {item.snippet}
                    </p>
                  )}
                </li>
              ))}
            </ol>
          )}
        </div>
      )}
    </div>
  );
}

// `getErrorMessage` lives in `frontend/src/api/errors.ts` — extracted
// in R4's simplify pass once this component became the third caller.
