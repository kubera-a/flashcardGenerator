import { useCallback, useEffect, useRef, useState } from 'react';
import { ragApi } from '../../api/client';
import { TOP_K_EXPLAIN } from '../../api/rag-config';
import { FatalStreamError, streamRagQuery } from '../../api/rag-stream';
import type { RAGAnswer, RAGCitation } from '../../types';
import { ErrorBanner } from '../../components/ErrorBanner';
import { CitationPanel } from '../../components/CitationPanel';

// ExplainPanel — per-card RAG affordance.
//
// R3 refactor: was a one-shot `useMutation` against `POST /rag/query`
// (JSON). Now opens an SSE stream against `POST /rag/query/stream`
// (token-by-token) and falls back to the JSON endpoint if the stream
// can't be opened (HTTP error, non-text/event-stream response, etc).
//
// Streaming flow:
//   1. User clicks Explain → `streamRagQuery` opens an SSE connection.
//   2. `retrieved` event arrives (~50-200 ms) → loading state continues
//      but we know retrieval succeeded; chip skeletons can render here
//      in a future enhancement.
//   3. `token` events stream in → we append each to `answerText`.
//   4. `citations` event arrives → we set `citations`. Stream closes.
//   5. `error` event (terminal) → we set `streamError` for the banner.
//
// Fallback: if the SSE call rejects (FatalStreamError or any
// pre-stream HTTP error), we transparently fire the R2 `ragApi.query`
// JSON call. The user sees a single round-trip latency rather than a
// failed banner.
//
// Regenerate: cancels any in-flight stream via AbortController and
// reissues. Mid-stream retry is unsound (see learning-docs/08); this
// is the user-facing recovery path.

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
  const [answerText, setAnswerText] = useState('');
  const [citations, setCitations] = useState<RAGCitation[]>([]);
  const [retrievedReady, setRetrievedReady] = useState(false);
  const [isPending, setIsPending] = useState(false);
  const [streamError, setStreamError] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  const queryText = [cardFront, cardBack].filter(Boolean).join('\n');

  // Cancels any in-flight stream cleanly. Used by Regenerate and the
  // unmount cleanup so we never leak fetch connections.
  const cancelInFlight = useCallback(() => {
    if (abortRef.current) {
      abortRef.current.abort();
      abortRef.current = null;
    }
  }, []);

  const runFallbackJsonQuery = useCallback(
    async (isActive: () => boolean) => {
      // R2 JSON endpoint is the safe degradation when SSE can't open.
      //
      // CRITIQUE-r3-cycle2.md #1 — the JSON request can take 200-2000ms.
      // If a Regenerate fires while the fallback is in flight, the
      // old fallback's `setAnswerText` / `setCitations` would overwrite
      // the new stream's progressive state. Guard both the request
      // result and the state mutations against staleness via the
      // same `isActive()` closure the caller threads in.
      const resp = await ragApi.query({
        query: queryText,
        paper_id: paperId,
        top_k: TOP_K_EXPLAIN,
      });
      if (!isActive()) return;
      const ans = resp.data as RAGAnswer;
      setAnswerText(ans.answer);
      setCitations(ans.citations);
    },
    [paperId, queryText],
  );

  const runStream = useCallback(async () => {
    cancelInFlight();
    const ac = new AbortController();
    abortRef.current = ac;
    // CRITIQUE-r3.md #3 — capture this stream's identity. Handlers and
    // the catch block must verify they're still the active stream
    // before mutating state. Without this guard, a Regenerate that
    // aborts THIS stream produces a stale-closure race: THIS catch's
    // `setIsPending(false)` fires after the new run's `setIsPending(true)`.
    const isActive = () => abortRef.current === ac;

    setAnswerText('');
    setCitations([]);
    setRetrievedReady(false);
    setStreamError(null);
    setIsPending(true);

    try {
      await streamRagQuery(
        { query: queryText, paper_id: paperId, top_k: TOP_K_EXPLAIN },
        {
          onRetrieved: () => {
            if (isActive()) setRetrievedReady(true);
          },
          onToken: (t) => {
            if (isActive()) setAnswerText((prev) => prev + t);
          },
          onCitations: (cs) => {
            if (isActive()) setCitations(cs);
          },
          onError: (msg) => {
            if (isActive()) setStreamError(msg);
          },
          onDone: () => {
            if (isActive()) {
              setIsPending(false);
              abortRef.current = null;
            }
          },
        },
        ac.signal,
      );
    } catch (err) {
      // Stream couldn't even open — fall back to the JSON endpoint
      // (R2 surface). FatalStreamError comes from a non-200 HTTP
      // response or a non-text/event-stream content-type. Either way,
      // the same query may still succeed via the JSON path because
      // pre-stream HTTP errors only block streaming, not the broader
      // backend (e.g. an old proxy stripping `text/event-stream`).
      //
      // CRITIQUE-r3.md #3 — if we're no longer the active stream
      // (a Regenerate took over), skip the fallback AND any state
      // mutations. The new run owns the state now.
      if (!isActive()) return;
      if (ac.signal.aborted) {
        setIsPending(false);
        return;
      }
      const isFatal = err instanceof FatalStreamError;
      try {
        // CRITIQUE-r3-cycle2.md #1 — thread `isActive` through so the
        // fallback can drop state mutations if a Regenerate takes over
        // mid-flight.
        await runFallbackJsonQuery(isActive);
      } catch (jsonErr) {
        // Both paths failed — surface the JSON error (it carries the
        // structured `detail` from FastAPI). The FatalStreamError is
        // logged below but not shown; otherwise the banner would say
        // "RAG stream failed: 500 ..." which is less actionable than
        // axios's "Network Error" / "request failed with status 502".
        if (isFatal) {
          console.warn('Stream open failed; JSON fallback also failed', err);
        }
        if (isActive()) setStreamError(getErrorMessage(jsonErr));
      } finally {
        if (isActive()) {
          setIsPending(false);
          abortRef.current = null;
        }
      }
    }
  }, [cancelInFlight, paperId, queryText, runFallbackJsonQuery]);

  // Cancel any in-flight stream when the component unmounts. Without
  // this an Explain expansion left open during navigation would keep
  // streaming bytes the user will never see.
  useEffect(() => {
    return () => {
      cancelInFlight();
    };
  }, [cancelInFlight]);

  const handleToggle = () => {
    const next = !open;
    setOpen(next);
    // Fire on first expand only if we haven't fetched yet.
    if (
      next &&
      !answerText &&
      !citations.length &&
      !isPending &&
      !streamError
    ) {
      void runStream();
    }
  };

  const handleRegenerate = () => {
    setSelectedCitation(null);
    void runStream();
  };

  // CRITIQUE-r2-cycle2.md #3 — memoise the citation-close handler so
  // CitationPanel's keydown/mousedown useEffects don't re-attach
  // document listeners on every ExplainPanel render.
  const handleCloseCitation = useCallback(() => {
    setSelectedCitation(null);
  }, []);

  const hasContent = answerText.length > 0 || citations.length > 0;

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
          {isPending && !answerText && (
            <div
              className="explain-panel__loading"
              role="status"
              aria-label="Loading explanation"
            >
              {retrievedReady
                ? 'Generating explanation...'
                : 'Retrieving passages...'}
            </div>
          )}

          {streamError && !isPending && (
            <ErrorBanner message={streamError} variant="error" />
          )}

          {(answerText || citations.length > 0) && (
            <>
              {/* CRITIQUE-r3.md #4 — `aria-live="polite"` so screen
                  readers announce the streaming text as tokens arrive.
                  `aria-atomic="false"` makes the AT announce only the
                  delta, not re-read the entire growing accumulator on
                  each token update. */}
              <div
                className="explain-panel__answer"
                aria-live="polite"
                aria-atomic="false"
              >
                {answerText}
              </div>
              {citations.length > 0 && (
                <div
                  className="explain-panel__citations"
                  aria-label="Citation chips"
                >
                  {citations.map((citation, idx) => (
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
            </>
          )}

          {(hasContent || streamError) && !isPending && (
            <div className="explain-panel__actions">
              <button
                type="button"
                className="btn btn-secondary"
                onClick={handleRegenerate}
              >
                Regenerate
              </button>
            </div>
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

// `error` from the JSON fallback is `unknown`. Axios errors carry a
// `response.data.detail` field that the FastAPI handler emits (the
// stable contract from R2). Fall back to `Error.message` then to a
// generic string.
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
