import { useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import type { AnkiConnectStatusResponse, SessionWithStats } from '../../types';

interface Props {
  session: SessionWithStats;
  hasImages: boolean;
  ankiStatus: AnkiConnectStatusResponse | undefined;
  pendingCardIds: number[];
  isBatchApproving: boolean;
  isFinalizing: boolean;
  isSendingToAnki: boolean;
  isDownloadingCsv: boolean;
  isExportingWithMedia: boolean;
  onRename: (id: number, name: string) => void;
  onBatchApprove: (cardIds: number[]) => void;
  onFinalize: () => void;
  onSendToAnki: () => void;
  onDownloadCsv: () => void;
  onExportWithMedia: () => void;
}

// Header strip for the review page: back nav, session title (with rename),
// status badge, count summary, and the action buttons (batch approve,
// finalize, export). Stays purely presentational beyond the local rename
// editor state.
export function ReviewHeader({
  session,
  hasImages,
  ankiStatus,
  pendingCardIds,
  isBatchApproving,
  isFinalizing,
  isSendingToAnki,
  isDownloadingCsv,
  isExportingWithMedia,
  onRename,
  onBatchApprove,
  onFinalize,
  onSendToAnki,
  onDownloadCsv,
  onExportWithMedia,
}: Props) {
  const navigate = useNavigate();
  const [isRenamingSession, setIsRenamingSession] = useState(false);
  const [renameValue, setRenameValue] = useState('');
  const renameInputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (isRenamingSession && renameInputRef.current) {
      renameInputRef.current.focus();
      renameInputRef.current.select();
    }
  }, [isRenamingSession]);

  const remainingCards = session.card_count - session.rejected_count;
  const showExports = remainingCards > 0;

  return (
    <div className="review-header">
      <div className="header-info">
        <button className="btn btn-secondary" onClick={() => navigate('/')}>
          &larr; Back
        </button>
        {isRenamingSession ? (
          <input
            ref={renameInputRef}
            className="session-name-input"
            style={{ fontSize: '1.5rem' }}
            value={renameValue}
            onChange={(e) => setRenameValue(e.target.value)}
            onBlur={() => {
              const trimmed = renameValue.trim();
              if (trimmed && trimmed !== (session.display_name || session.filename)) {
                onRename(session.id, trimmed);
              }
              // Cycle 1 Finding #10 — reset renameValue on blur for symmetry
              // with the Escape path. Otherwise stale draft text persists into
              // the next rename attempt (rare but reachable; harmless because
              // the pencil click re-seeds, but the asymmetry is a footgun).
              setRenameValue('');
              setIsRenamingSession(false);
            }}
            onKeyDown={(e) => {
              if (e.key === 'Enter') {
                (e.target as HTMLInputElement).blur();
              } else if (e.key === 'Escape') {
                setRenameValue('');
                setIsRenamingSession(false);
              }
            }}
          />
        ) : (
          <div className="session-name-row">
            <h2>{session.display_name || session.filename}</h2>
            <button
              className="btn-icon"
              onClick={() => {
                setRenameValue(session.display_name || session.filename);
                setIsRenamingSession(true);
              }}
              title="Rename session"
            >
              &#9998;
            </button>
          </div>
        )}
        <span className={`status-badge ${session.status}`}>{session.status}</span>
      </div>

      <div className="header-stats">
        <span className="stat"><strong>{session.card_count}</strong> Total</span>
        <span className="stat approved"><strong>{session.approved_count}</strong> Approved</span>
        <span className="stat rejected"><strong>{session.rejected_count}</strong> Rejected</span>
        <span className="stat pending"><strong>{session.pending_count}</strong> Pending</span>
      </div>

      <div className="header-actions">
        {session.pending_count > 0 && (
          <button
            className="btn btn-success"
            onClick={() => {
              if (confirm(`Approve all ${session.pending_count} pending cards?`)) {
                if (pendingCardIds.length > 0) {
                  onBatchApprove(pendingCardIds);
                }
              }
            }}
            disabled={isBatchApproving}
          >
            {isBatchApproving ? 'Approving...' : `Approve All (${session.pending_count})`}
          </button>
        )}
        {session.status !== 'finalized' && session.pending_count === 0 && session.card_count > 0 && (
          <button
            className="btn btn-primary"
            onClick={onFinalize}
            disabled={isFinalizing}
          >
            {isFinalizing ? 'Finalizing...' : 'Finalize Session'}
          </button>
        )}
        {showExports && (
          <>
            <button
              className="btn btn-primary"
              onClick={onSendToAnki}
              disabled={isSendingToAnki || !ankiStatus?.available}
              title={ankiStatus?.available
                ? 'Send cards directly to Anki via AnkiConnect'
                : 'Anki is not running or AnkiConnect is not installed'}
            >
              {isSendingToAnki ? 'Sending...' : 'Send to Anki'}
            </button>
            <button
              className="btn btn-secondary"
              onClick={onDownloadCsv}
              disabled={isDownloadingCsv}
            >
              {isDownloadingCsv ? 'Downloading...' : 'Download CSV'}
            </button>
            {hasImages && (
              <button
                className="btn btn-secondary"
                onClick={onExportWithMedia}
                disabled={isExportingWithMedia}
              >
                {isExportingWithMedia ? 'Exporting...' : 'Export with Images'}
              </button>
            )}
          </>
        )}
      </div>
    </div>
  );
}
