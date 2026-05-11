import { fetchEventSource } from '@microsoft/fetch-event-source';
import type { RAGCitation, RAGQueryRequest } from '../types';

// Streaming RAG client (R3).
//
// Why this lives outside `client.ts`: the axios-shaped `ragApi` is a
// request/response surface; the streaming endpoint is an SSE source.
// They share a base URL but nothing else (response shape, error model,
// cancellation pattern all diverge). Keeping the SSE consumer in its
// own module makes the diff between "use streaming" and "use JSON"
// explicit at every call site (ExplainPanel falls back from this to
// ragApi.query() on stream connection failure).
//
// Why `@microsoft/fetch-event-source` rather than native EventSource:
// the native browser API is GET-only and forbids custom headers (see
// SURVEY-rag-streaming §Axis C). POST + JSON body is non-negotiable
// for a query endpoint that takes structured input. The Microsoft
// polyfill is `fetch`-based, supports POST, custom headers, and
// integrates with `AbortSignal` for cancellation — the latter is what
// the Regenerate button reuses to cancel the in-flight stream before
// reissuing.

// Base URL mirrors `frontend/src/api/client.ts`. Kept inline so this
// module has no dependency on the axios instance.
const API_BASE_URL = import.meta.env.DEV
  ? 'http://localhost:8000/api/v1'
  : '/api/v1';

// Server-Sent Events the streaming endpoint emits. Mirrors the
// service-layer event types in `backend/services/rag_service.py`:
//
//   retrieved: chunk metadata so the UI can render citation skeletons
//              before the first token arrives.
//   token:     a text delta (typed string). Concat to the accumulator.
//   citations: terminal success — the validated citation list.
//   error:     terminal failure — short string. Frontend shows
//              ErrorBanner + Regenerate.
export interface StreamRetrievedItem {
  chunk_id: number;
  paper_id: number;
  page_start: number | null;
  page_end: number | null;
}

export interface RagStreamHandlers {
  onRetrieved?: (items: StreamRetrievedItem[]) => void;
  onToken?: (chunk: string) => void;
  onCitations?: (citations: RAGCitation[]) => void;
  onError?: (message: string) => void;
  // Called once the SSE connection closes — either after a terminal
  // event (citations/error) or via AbortSignal. Consumers use this
  // to clear loading state regardless of the terminal type.
  onDone?: () => void;
}

/**
 * Open an SSE stream against `/api/v1/rag/query/stream` and dispatch
 * typed events to the supplied handlers.
 *
 * Pre-stream errors (the server returns 422 because `query` is empty
 * or `top_k` is out of range, or the network is down before any
 * event arrives) reject the returned promise. The caller's
 * fallback-to-JSON path lives in the rejection branch.
 *
 * Mid-stream errors arrive as `event: error` and are dispatched to
 * `onError`. The promise still resolves (not rejects) after a
 * mid-stream error so the caller can render the partial answer +
 * Regenerate without double-handling. The `onDone` handler always
 * fires last.
 *
 * Cancellation: pass `signal` from an `AbortController`. The promise
 * resolves immediately on abort (the consumer's `onDone` fires).
 *
 * @param body - same shape as `RAGQueryRequest` server-side.
 * @param handlers - per-event-type callbacks; all optional.
 * @param signal - optional AbortSignal for user-cancel (Regenerate).
 */
export async function streamRagQuery(
  body: RAGQueryRequest,
  handlers: RagStreamHandlers,
  signal?: AbortSignal,
): Promise<void> {
  await fetchEventSource(`${API_BASE_URL}/rag/query/stream`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
    signal,
    // Override the library default (`false` = close-on-hidden).
    // Setting `openWhenHidden: true` keeps the SSE stream open when
    // the tab is backgrounded — the answer still arrives if the user
    // momentarily switches tabs (e.g. to look up a related paper).
    //
    // Connection-drop retry is a SEPARATE concern, controlled by
    // `onerror` re-throwing below (we don't want auto-retry on RAG;
    // a mid-stream failure surfaces as `event: error` and the user
    // clicks Regenerate). See SURVEY-rag-streaming §Axis C.
    openWhenHidden: true,
    onopen: async (response) => {
      // Reject pre-stream HTTP errors (422 on empty query / bad top_k,
      // 5xx on backend death). The library will retry by default;
      // throwing FatalError suppresses retry and rejects this promise
      // so the ExplainPanel fallback path runs.
      if (
        !response.ok ||
        !response.headers.get('content-type')?.startsWith('text/event-stream')
      ) {
        throw new FatalStreamError(
          `RAG stream failed: ${response.status} ${response.statusText}`,
        );
      }
    },
    onmessage(ev) {
      // `ev.event` is the SSE event type (`event: <name>` line).
      // `ev.data` is the JSON-serialized payload. Each branch parses
      // defensively so a malformed frame (e.g. partial JSON) doesn't
      // bring down the connection.
      try {
        const parsed = JSON.parse(ev.data);
        switch (ev.event) {
          case 'retrieved':
            handlers.onRetrieved?.(parsed as StreamRetrievedItem[]);
            break;
          case 'token':
            handlers.onToken?.(parsed as string);
            break;
          case 'citations':
            handlers.onCitations?.(parsed as RAGCitation[]);
            break;
          case 'error':
            handlers.onError?.(typeof parsed === 'string' ? parsed : String(parsed));
            break;
          default:
            // Unknown event — ignore. Forward compatibility with future
            // additions (e.g. a `partial-citations` event).
            break;
        }
      } catch {
        // Malformed JSON payload — surface as a soft error.
        handlers.onError?.('Malformed stream payload');
      }
    },
    onerror(err) {
      // Either a transport error (network drop) or a `FatalStreamError`
      // we threw from onopen. Rethrow to stop retries; the outer
      // `await fetchEventSource(...)` rejects with this error.
      throw err;
    },
    onclose() {
      // Server closed the connection normally (after citations or
      // error events). Signal completion to the consumer.
      handlers.onDone?.();
    },
  });
}

/**
 * Marker error so the ExplainPanel fallback path can distinguish
 * "stream couldn't even open" (fall back to JSON `/rag/query`) from
 * "stream opened and surfaced a typed error event" (don't fall back
 * — the same query just hit a real problem).
 */
export class FatalStreamError extends Error {
  override name = 'FatalStreamError';
}
