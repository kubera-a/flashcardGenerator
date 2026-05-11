import { useCallback, useState } from 'react';
import { useMutation } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import { papersApi, type RelatedPapersBody } from '../../api/client';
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

  const queryText = [cardFront, cardBack].filter(Boolean).join('\n');

  const mutation = useMutation<RelatedPapersResponse, Error, RelatedPapersBody>({
    mutationFn: async (body) => {
      const resp = await papersApi.findRelated(body);
      return resp.data as RelatedPapersResponse;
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

  const items: RelatedPaperItem[] = mutation.data?.items ?? [];

  return (
    <div className="related-papers-chip">
      <button
        type="button"
        className="btn btn-secondary related-papers-toggle"
        aria-expanded={open}
        onClick={handleToggle}
      >
        {open ? 'Hide related papers' : 'Find related papers'}
      </button>

      {open && (
        <div
          className="related-papers-chip__popover"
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
                message={getErrorMessage(mutation.error)}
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

// Axios errors carry a `response.data.detail` field that FastAPI emits
// for validation errors. Same shape as the helpers in ExplainPanel /
// AskLibraryPage — see comment on AskLibraryPage.getErrorMessage for
// the why-not-hoist rationale.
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
  return 'Failed to find related papers. Please try again.';
}
