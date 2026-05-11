import { useState } from 'react';
import { useParams } from 'react-router-dom';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { sessionsApi, cardsApi, exportApi, papersApi } from '../api/client';
import type {
  Card,
  SessionWithStats,
  RejectionType,
  AnkiConnectStatusResponse,
  AnkiConnectExportResponse,
} from '../types';
import { ErrorBanner, type BannerVariant } from '../components/ErrorBanner';
import { CardList } from './review/CardList';
import { ReviewHeader } from './review/ReviewHeader';

interface FlashMessage {
  text: string;
  variant: BannerVariant;
}

// ReviewPage is now a thin composition: it owns routing params, react-query
// queries/mutations, and a single FlashMessage banner state. The header strip,
// the card list, and the per-card editor live under `pages/review/` so this
// file stays under the 350-line limit set by ROADMAP M7.
export default function ReviewPage() {
  const { sessionId } = useParams<{ sessionId: string }>();
  const queryClient = useQueryClient();
  const [filter, setFilter] = useState<string>('all');
  const [flash, setFlash] = useState<FlashMessage | null>(null);

  const showError = (text: string) => setFlash({ text, variant: 'error' });
  const showSuccess = (text: string) => setFlash({ text, variant: 'success' });
  const showInfo = (text: string) => setFlash({ text, variant: 'info' });

  const renameMutation = useMutation({
    mutationFn: ({ id, name }: { id: number; name: string }) => sessionsApi.rename(id, name),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['session', sessionId] });
    },
    onError: () => showError('Failed to rename session.'),
  });

  const { data: session, isLoading: sessionLoading } = useQuery({
    queryKey: ['session', sessionId],
    queryFn: async () => {
      const response = await sessionsApi.get(Number(sessionId));
      return response.data as SessionWithStats;
    },
    refetchInterval: (query) => {
      const data = query.state.data as SessionWithStats | undefined;
      return data?.status === 'processing' ? 2000 : false;
    },
  });

  const { data: cards, isLoading: cardsLoading } = useQuery({
    queryKey: ['cards', sessionId, filter],
    queryFn: async () => {
      const status = filter === 'all' ? undefined : filter;
      const response = await cardsApi.getForSession(Number(sessionId), status);
      return response.data as Card[];
    },
    enabled: session?.status !== 'processing',
  });

  // R2: look up the Paper bound to this session, if any, so the
  // ExplainPanel can scope RAG retrieval to that Paper. Best-effort:
  // a failure (no Paper exists yet, network blip) leaves paperId
  // null and the panel falls back to cross-library mode.
  //
  // CRITIQUE-r2.md #3 — paginate through pages until either the match
  // is found or `PAPER_BRIDGE_PAGE_CAP` is hit. The cap defends
  // against pathological libraries (>10000 papers) without hanging
  // the page. If the cap is reached without a match, paperId stays
  // null (cross-library fallback) — same fallback behaviour as before,
  // but now the boundary is 10000 papers rather than 200. A dedicated
  // `GET /papers?source_session_id=:id` endpoint would be O(1)
  // server-side; that's a v1.5 backend production-delta.
  const { data: linkedPaperId } = useQuery({
    queryKey: ['session-paper', sessionId],
    queryFn: async (): Promise<number | null> => {
      const sid = Number(sessionId);
      const PAGE_SIZE = 200;
      const PAPER_BRIDGE_PAGE_CAP = 50; // 50 × 200 = 10000 papers
      for (let page = 1; page <= PAPER_BRIDGE_PAGE_CAP; page += 1) {
        const resp = await papersApi.list({ page, page_size: PAGE_SIZE });
        const items = (resp.data?.items ?? []) as Array<{
          id: number;
          source_session_id: number | null;
        }>;
        const total = (resp.data?.total ?? 0) as number;
        const match = items.find((p) => p.source_session_id === sid);
        if (match) return match.id;
        // Stop when we've seen every paper or the page came back empty.
        if (items.length === 0) return null;
        if (page * PAGE_SIZE >= total) return null;
      }
      return null;
    },
    enabled: session?.status !== 'processing',
    // The session-to-paper binding doesn't change while we're on the
    // page; cache aggressively. A 5-minute stale window means a user
    // who just bound a Paper might wait briefly for the chip to
    // appear — acceptable for v1.
    staleTime: 5 * 60 * 1000,
  });

  const invalidateSessionAndCards = () => {
    queryClient.invalidateQueries({ queryKey: ['cards', sessionId] });
    queryClient.invalidateQueries({ queryKey: ['session', sessionId] });
  };

  const approveMutation = useMutation({
    mutationFn: (id: number) => cardsApi.approve(id),
    onSuccess: invalidateSessionAndCards,
    onError: () => showError('Failed to approve card.'),
  });

  const rejectMutation = useMutation({
    mutationFn: ({ id, reason, type }: { id: number; reason: string; type: RejectionType }) =>
      cardsApi.reject(id, reason, type),
    onSuccess: invalidateSessionAndCards,
    onError: () => showError('Failed to reject card.'),
  });

  const editMutation = useMutation({
    mutationFn: ({ id, front, back }: { id: number; front: string; back: string }) =>
      cardsApi.edit(id, front, back),
    onSuccess: invalidateSessionAndCards,
    onError: () => showError('Failed to save edits.'),
  });

  const autoCorrectMutation = useMutation({
    mutationFn: (id: number) => cardsApi.autoCorrect(id),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['cards', sessionId] }),
    onError: () => showError('Auto-correct failed. Please try again.'),
  });

  const batchApproveMutation = useMutation({
    mutationFn: (cardIds: number[]) => cardsApi.batchApprove(cardIds),
    onSuccess: invalidateSessionAndCards,
    onError: () => showError('Failed to batch-approve cards.'),
  });

  const finalizeMutation = useMutation({
    mutationFn: () => sessionsApi.finalize(Number(sessionId)),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['session', sessionId] });
      showSuccess('Session finalized. Prompt suggestions will be generated based on your feedback.');
    },
    onError: () => showError('Failed to finalize session.'),
  });

  const downloadCsvMutation = useMutation({
    mutationFn: async () => {
      const response = await exportApi.exportSession(Number(sessionId));
      return response.data;
    },
    onSuccess: async (data) => {
      try {
        const baseUrl = import.meta.env.DEV ? 'http://localhost:8000' : '';
        const downloadUrl = `${baseUrl}${data.download_url}`;
        const response = await fetch(downloadUrl);
        const blob = await response.blob();
        const url = window.URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = data.filename || 'flashcards.csv';
        document.body.appendChild(a);
        a.click();
        window.URL.revokeObjectURL(url);
        document.body.removeChild(a);
      } catch (err) {
        console.error('CSV download failed:', err);
        showError('Failed to download CSV. Please try again.');
      }
    },
    onError: (error) => {
      console.error('CSV download failed:', error);
      showError('Failed to download CSV. Please try again.');
    },
  });

  const exportWithMediaMutation = useMutation({
    mutationFn: async () => {
      const response = await exportApi.exportSessionWithMedia(Number(sessionId));
      return response.data;
    },
    onSuccess: (data) => {
      const imagesPart = data.image_count > 0 ? ` and ${data.image_count} images` : '';
      showSuccess(`Exported ${data.card_count} cards${imagesPart} to folder: ${data.folder_name}`);
    },
    onError: (error) => {
      console.error('Export with media failed:', error);
      showError('Failed to export with media. Please try again.');
    },
  });

  const { data: ankiStatus } = useQuery<AnkiConnectStatusResponse>({
    queryKey: ['anki-connect-status'],
    queryFn: async () => {
      const response = await exportApi.ankiConnectStatus();
      return response.data;
    },
    refetchInterval: 30000,
    enabled: (session?.card_count ?? 0) - (session?.rejected_count ?? 0) > 0,
  });

  const sendToAnkiMutation = useMutation<AnkiConnectExportResponse>({
    mutationFn: async () => {
      const response = await exportApi.sendToAnki(Number(sessionId));
      return response.data;
    },
    onSuccess: (data) => {
      const imagesPart = data.images_sent > 0 ? ` with ${data.images_sent} images` : '';
      if (data.success) {
        showSuccess(`Sent ${data.cards_sent} cards to Anki deck "${data.deck_name}"${imagesPart}.`);
      } else {
        const errorList = data.errors.length > 0 ? `: ${data.errors.join('; ')}` : '';
        showInfo(`Sent ${data.cards_sent} cards to Anki deck "${data.deck_name}"${errorList}`);
      }
    },
    onError: (error: unknown) => {
      const detail =
        (error as { response?: { data?: { detail?: string } } })?.response?.data?.detail ||
        'Failed to send to Anki. Is Anki running with AnkiConnect?';
      showError(detail);
    },
  });

  const hasImages =
    session?.source_type === 'markdown' ||
    Boolean((session?.pdf_metadata as Record<string, unknown> | null)?.image_count);

  if (sessionLoading) {
    return <div className="loading">Loading session...</div>;
  }
  if (!session) {
    return <div className="error">Session not found</div>;
  }

  const progress = session.total_chunks > 0
    ? Math.round((session.processed_chunks / session.total_chunks) * 100)
    : 0;

  const pendingCardIds = cards?.filter((c) => c.status === 'pending').map((c) => c.id) ?? [];

  return (
    <div className="review-page">
      {flash && (
        <ErrorBanner
          message={flash.text}
          variant={flash.variant}
          onDismiss={() => setFlash(null)}
        />
      )}

      <ReviewHeader
        session={session}
        hasImages={Boolean(hasImages)}
        ankiStatus={ankiStatus}
        pendingCardIds={pendingCardIds}
        isBatchApproving={batchApproveMutation.isPending}
        isFinalizing={finalizeMutation.isPending}
        isSendingToAnki={sendToAnkiMutation.isPending}
        isDownloadingCsv={downloadCsvMutation.isPending}
        isExportingWithMedia={exportWithMediaMutation.isPending}
        onRename={(id, name) => renameMutation.mutate({ id, name })}
        onBatchApprove={(ids) => batchApproveMutation.mutate(ids)}
        onFinalize={() => finalizeMutation.mutate()}
        onSendToAnki={() => sendToAnkiMutation.mutate()}
        onDownloadCsv={() => downloadCsvMutation.mutate()}
        onExportWithMedia={() => exportWithMediaMutation.mutate()}
      />

      {session.status === 'processing' && (
        <div className="processing-status">
          <p>Processing PDF and generating flashcards...</p>
          <div className="progress-bar large">
            <div className="progress-fill" style={{ width: `${progress}%` }} />
          </div>
          <p className="progress-text">
            {session.processed_chunks} / {session.total_chunks} chunks processed ({progress}%)
          </p>
        </div>
      )}

      {session.status !== 'processing' && (
        <CardList
          cards={cards}
          cardsLoading={cardsLoading}
          sessionId={Number(sessionId)}
          paperId={linkedPaperId ?? null}
          filter={filter}
          onFilterChange={setFilter}
          onApprove={(id) => approveMutation.mutate(id)}
          onReject={(id, reason, type) => rejectMutation.mutate({ id, reason, type })}
          onEdit={(id, front, back) => editMutation.mutate({ id, front, back })}
          onAutoCorrect={(id) => autoCorrectMutation.mutate(id)}
        />
      )}
    </div>
  );
}
