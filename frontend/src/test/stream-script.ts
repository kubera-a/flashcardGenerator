// Shared test helper: drive a `streamRagQuery` vitest mock through a
// scripted sequence of SSE events.
//
// Extracted from per-test duplicates in `ExplainPanel.test.tsx` and
// `AskLibraryPage.test.tsx` (CRITIQUE-r3.md #5). Both files previously
// defined a near-identical `ScriptEvent` union + `makeStreamScript`
// implementation; they would drift when a new event type was added
// (R4 hints at `partial-citations`). One copy, one update site.
//
// Usage:
//   import { makeStreamScript, type ScriptEvent } from '../../test/stream-script';
//   vi.mocked(streamRagQuery).mockImplementation(makeStreamScript([
//     { type: 'retrieved', data: [] },
//     { type: 'token', data: 'hello ' },
//     { type: 'token', data: 'world' },
//     { type: 'citations', data: [] },
//   ]));
//
// Each scripted event fires inside a microtask (`await Promise.resolve()`)
// so React can flush re-renders between handlers — tests can assert
// intermediate UI states (e.g. partial answer text).

import type {
  RagStreamHandlers,
  StreamRetrievedItem,
} from '../api/rag-stream';
import type { RAGCitation, RAGQueryRequest } from '../types';

export type ScriptEvent =
  | { type: 'retrieved'; data: StreamRetrievedItem[] }
  | { type: 'token'; data: string }
  | { type: 'citations'; data: RAGCitation[] }
  | { type: 'error'; data: string };

export function makeStreamScript(events: ScriptEvent[]) {
  return async (
    _body: RAGQueryRequest,
    handlers: RagStreamHandlers,
    signal?: AbortSignal,
  ): Promise<void> => {
    for (const ev of events) {
      if (signal?.aborted) return;
      // Yield each event in a microtask so React can re-render
      // between them (tests assert intermediate states).
      await Promise.resolve();
      switch (ev.type) {
        case 'retrieved':
          handlers.onRetrieved?.(ev.data);
          break;
        case 'token':
          handlers.onToken?.(ev.data);
          break;
        case 'citations':
          handlers.onCitations?.(ev.data);
          break;
        case 'error':
          handlers.onError?.(ev.data);
          break;
      }
    }
    handlers.onDone?.();
  };
}
