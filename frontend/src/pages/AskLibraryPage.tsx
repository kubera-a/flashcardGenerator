import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ragApi } from '../api/client';
import { TOP_K_ASK_LIBRARY } from '../api/rag-config';
import { FatalStreamError, streamRagQuery } from '../api/rag-stream';
import type { RAGAnswer, RAGCitation } from '../types';
import { ErrorBanner } from '../components/ErrorBanner';
import { CitationPanel } from '../components/CitationPanel';

// AskLibraryPage — standalone /ask surface for cross-library questions
// (Flow 2 in BRAINSTORM-V2). Per RAG-DECISIONS.md §1, this page uses
// top_k=8 (multi-paper retrieval) and streams via SSE — the longer
// answers and broader retrieval make TTFT matter most here.
//
// Layout:
//   - Search input + Ask button at top (form submit fires the stream).
//   - Empty state: copy from the spec ("Ask any question about your
//     library.") — shown when there's no answer text, no citations,
//     no in-flight stream, no error.
//   - Streaming answer area: tokens append progressively.
//   - Footnote-style citations grouped by paper_id at the bottom.
//   - ErrorBanner + Regenerate on error.

interface FootnoteGroup {
  paper_id: number;
  citations: RAGCitation[];
}

// Single-paper Explain uses chips; cross-library Ask uses grouped
// footnotes per paper. Same `Citation` envelope, different visual
// treatment — the side-panel passage view (CitationPanel) is shared.
function groupByPaper(citations: RAGCitation[]): FootnoteGroup[] {
  const byPaper = new Map<number, RAGCitation[]>();
  citations.forEach((c) => {
    const existing = byPaper.get(c.paper_id);
    if (existing) {
      existing.push(c);
    } else {
      byPaper.set(c.paper_id, [c]);
    }
  });
  return [...byPaper.entries()].map(([paper_id, cs]) => ({
    paper_id,
    citations: cs,
  }));
}

export default function AskLibraryPage() {
  const [draft, setDraft] = useState('');
  const [submittedQuery, setSubmittedQuery] = useState('');
  const [answerText, setAnswerText] = useState('');
  const [citations, setCitations] = useState<RAGCitation[]>([]);
  const [isPending, setIsPending] = useState(false);
  const [retrievedReady, setRetrievedReady] = useState(false);
  const [streamError, setStreamError] = useState<string | null>(null);
  const [selectedCitation, setSelectedCitation] = useState<RAGCitation | null>(
    null,
  );
  const abortRef = useRef<AbortController | null>(null);

  const cancelInFlight = useCallback(() => {
    if (abortRef.current) {
      abortRef.current.abort();
      abortRef.current = null;
    }
  }, []);

  const runFallbackJsonQuery = useCallback(
    async (query: string, isActive: () => boolean) => {
      // R4 (CRITIQUE-r3.md #6) — parity with ExplainPanel: when the
      // SSE stream can't open (proxy strips text/event-stream, server
      // is degraded, etc.), fall back to the R2 JSON endpoint. The
      // user gets a one-shot answer instead of a generic "stream
      // failed" banner that Regenerate would just re-fail on.
      const resp = await ragApi.query({
        query,
        paper_id: null,
        top_k: TOP_K_ASK_LIBRARY,
      });
      if (!isActive()) return;
      const ans = resp.data as RAGAnswer;
      setAnswerText(ans.answer);
      setCitations(ans.citations);
    },
    [],
  );

  const runStream = useCallback(
    async (query: string) => {
      cancelInFlight();
      const ac = new AbortController();
      abortRef.current = ac;
      // CRITIQUE-r3.md #3 — capture the active-stream identity inside
      // a closure so handlers AND the catch block can verify they're
      // still the active stream before mutating state. A NEW runStream
      // that aborts THIS one would otherwise see `setIsPending(false)`
      // fire from THIS catch after the new run set it to true.
      const isActive = () => abortRef.current === ac;

      setAnswerText('');
      setCitations([]);
      setRetrievedReady(false);
      setStreamError(null);
      setIsPending(true);

      try {
        // No paper_id → cross-library retrieval. top_k=8 per
        // RAG-DECISIONS.md §1 (Ask Library default).
        await streamRagQuery(
          { query, paper_id: null, top_k: TOP_K_ASK_LIBRARY },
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
        // R4 (CRITIQUE-r3.md #6) — mirror ExplainPanel's fallback path.
        //
        // If the stream rejected because it could never open (proxy
        // strips text/event-stream, network hostile to SSE), the R2
        // JSON endpoint usually still works. Show the user a one-shot
        // answer rather than a "RAG stream failed" banner that
        // Regenerate would just re-fail on.
        //
        // CRITIQUE-r3.md #3 — if we're no longer the active stream
        // (a Regenerate took over), skip ALL state mutations.
        if (!isActive()) return;
        if (ac.signal.aborted) {
          setIsPending(false);
          return;
        }
        const isFatal = err instanceof FatalStreamError;
        try {
          await runFallbackJsonQuery(query, isActive);
        } catch (jsonErr) {
          // Both paths failed — surface the JSON error (it carries the
          // structured `detail` from FastAPI). The FatalStreamError is
          // logged but not displayed; the JSON error is more actionable.
          if (isFatal) {
            console.warn(
              'Ask Library: stream open failed; JSON fallback also failed',
              err,
            );
          }
          if (isActive()) setStreamError(getErrorMessage(jsonErr));
        } finally {
          if (isActive()) {
            setIsPending(false);
            abortRef.current = null;
          }
        }
      }
    },
    [cancelInFlight, runFallbackJsonQuery],
  );

  // Cancel any in-flight stream on unmount.
  useEffect(() => {
    return () => {
      cancelInFlight();
    };
  }, [cancelInFlight]);

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    const q = draft.trim();
    if (!q) return;
    setSubmittedQuery(q);
    void runStream(q);
  };

  const handleRegenerate = () => {
    if (submittedQuery) {
      setSelectedCitation(null);
      void runStream(submittedQuery);
    }
  };

  const handleCloseCitation = useCallback(() => {
    setSelectedCitation(null);
  }, []);

  const footnoteGroups = useMemo(() => groupByPaper(citations), [citations]);

  const hasResults = answerText.length > 0 || citations.length > 0;
  const showEmptyState =
    !hasResults && !isPending && !streamError && !submittedQuery;

  return (
    <div className="ask-library-page">
      <h1>Ask your library</h1>

      <form
        className="ask-library-page__form"
        onSubmit={handleSubmit}
        aria-label="Ask the library"
      >
        <input
          type="text"
          className="ask-library-page__input"
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          placeholder="What is multi-head attention?"
          aria-label="Question"
        />
        <button
          type="submit"
          className="btn btn-primary"
          disabled={isPending || !draft.trim()}
        >
          Ask
        </button>
      </form>

      {showEmptyState && (
        <p className="ask-library-page__empty">
          Ask any question about your library.
        </p>
      )}

      {isPending && !answerText && (
        <div
          className="ask-library-page__loading"
          role="status"
          aria-label="Loading answer"
        >
          {retrievedReady ? 'Synthesizing answer...' : 'Retrieving passages...'}
        </div>
      )}

      {streamError && !isPending && (
        <div className="ask-library-page__error">
          <ErrorBanner message={streamError} variant="error" />
          <button
            type="button"
            className="btn btn-secondary"
            onClick={handleRegenerate}
          >
            Regenerate
          </button>
        </div>
      )}

      {(answerText || citations.length > 0) && (
        <section
          className="ask-library-page__answer"
          aria-label="Answer"
          data-testid="ask-library-answer"
        >
          {/* CRITIQUE-r3.md #4 — `aria-live="polite"` so screen readers
              announce the streaming text as tokens arrive.
              `aria-atomic="false"` tells the AT to announce only the
              delta, not re-read the entire growing accumulator on each
              update (the "full re-read" behaviour is unusable for a
              real-time stream). */}
          <div
            className="ask-library-page__answer-text"
            aria-live="polite"
            aria-atomic="false"
          >
            {answerText}
          </div>

          {footnoteGroups.length > 0 && (
            <section
              className="ask-library-page__citations"
              aria-label="Citations grouped by paper"
            >
              <h2>Citations</h2>
              {footnoteGroups.map((g) => (
                <div
                  key={g.paper_id}
                  className="ask-library-page__paper-group"
                  data-testid={`ask-library-paper-${g.paper_id}`}
                >
                  <h3>Paper {g.paper_id}</h3>
                  <ol>
                    {g.citations.map((c, idx) => (
                      <li key={`${c.chunk_id}-${idx}`}>
                        <button
                          type="button"
                          className="citation-footnote"
                          onClick={() => setSelectedCitation(c)}
                        >
                          {c.page !== null && c.page !== undefined
                            ? `p.${c.page}`
                            : `chunk ${c.chunk_id}`}
                        </button>
                        <span className="citation-quote"> {c.quote}</span>
                      </li>
                    ))}
                  </ol>
                </div>
              ))}
            </section>
          )}

          {!isPending && (
            <div className="ask-library-page__actions">
              <button
                type="button"
                className="btn btn-secondary"
                onClick={handleRegenerate}
              >
                Regenerate
              </button>
            </div>
          )}
        </section>
      )}

      {selectedCitation && (
        <CitationPanel
          citation={selectedCitation}
          onClose={handleCloseCitation}
        />
      )}
    </div>
  );
}

// Axios errors carry a `response.data.detail` field that FastAPI emits
// for validation errors and the 502 hallucinated-citation case. Fall
// back to `Error.message` then to a generic string. Same shape as
// ExplainPanel's helper — duplicated rather than shared because the
// two pages already differ in import surface; if a third caller needs
// it, hoist to `frontend/src/api/errors.ts`.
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
  return 'Failed to get an answer. Please try again.';
}
