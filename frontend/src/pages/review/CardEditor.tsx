import { useState } from 'react';
import type { Card, RejectionType } from '../../types';
import { renderWithImages } from './renderWithImages';
import { ExplainPanel } from './ExplainPanel';
import { RelatedPapersChip } from './RelatedPapersChip';

// Single-card editor. Owns the local "is editing / is rejecting" UI state and
// the draft text/reason values; flushes changes upward through the callbacks.
// Routing-level state (filter, current sessionId) stays in ReviewPage.

interface Props {
  card: Card;
  sessionId: number;
  // R2: paperId is the optional bridge from a session-bound card to
  // its source Paper (via papers.source_session_id). When null,
  // ExplainPanel falls back to cross-library scope.
  paperId?: number | null;
  onApprove: (id: number) => void;
  onReject: (id: number, reason: string, type: RejectionType) => void;
  onEdit: (id: number, front: string, back: string) => void;
  onAutoCorrect: (id: number) => void;
}

// Cycle 1 Finding #5 — single FSM state instead of parallel `isEditing` /
// `isRejecting` booleans. The booleans technically allowed the impossible
// `isEditing && isRejecting` combination; with `mode`, the type system rules
// it out at the source.
type CardMode = 'view' | 'editing' | 'rejecting';

const DEFAULT_REJECT_TYPE: RejectionType = 'unclear';

function statusColor(status: string): string {
  switch (status) {
    case 'approved': return '#10b981';
    case 'rejected': return '#ef4444';
    case 'edited': return '#3b82f6';
    default: return '#6b7280';
  }
}

export function CardEditor({ card, sessionId, paperId = null, onApprove, onReject, onEdit, onAutoCorrect }: Props) {
  const [mode, setMode] = useState<CardMode>('view');
  const [editFront, setEditFront] = useState(card.front);
  const [editBack, setEditBack] = useState(card.back);
  const [rejectReason, setRejectReason] = useState('');
  const [rejectType, setRejectType] = useState<RejectionType>(DEFAULT_REJECT_TYPE);

  // Cycle 1 Finding #6 — re-sync draft state to the latest prop when the card
  // changes underneath (e.g., after an auto-correct mutation invalidates the
  // cards query). Only sync while in `view` mode so we never clobber an
  // in-progress edit. The `key={card.id}` on `<CardEditor>` already protects
  // against switching to a different card; this guards the same-id-new-content
  // case.
  //
  // Use the React-recommended "store previous prop + reset during render"
  // pattern instead of `useEffect`: the lint rule
  // `react-hooks/set-state-in-effect` flags effect-driven derived state because
  // it triggers a cascading render. Updating state during render with a guard
  // is the supported way to derive state from props.
  // https://react.dev/reference/react/useState#storing-information-from-previous-renders
  const [prevCardKey, setPrevCardKey] = useState(`${card.front}\0${card.back}`);
  const currentCardKey = `${card.front}\0${card.back}`;
  if (mode === 'view' && prevCardKey !== currentCardKey) {
    setPrevCardKey(currentCardKey);
    setEditFront(card.front);
    setEditBack(card.back);
  }

  const handleSaveEdit = () => {
    onEdit(card.id, editFront, editBack);
    setMode('view');
  };

  // Cycle 1 Finding #6 — Cancel resets drafts to current card values so the
  // next Edit click sees fresh content, not the previous (cancelled) draft.
  const handleCancelEdit = () => {
    setEditFront(card.front);
    setEditBack(card.back);
    setMode('view');
  };

  const handleReject = () => {
    if (rejectReason.trim()) {
      onReject(card.id, rejectReason, rejectType);
      setRejectReason('');
      setRejectType(DEFAULT_REJECT_TYPE);
      setMode('view');
    }
  };

  // Cycle 1 Finding #6 — symmetric reset for the rejection cancel path.
  const handleCancelReject = () => {
    setRejectReason('');
    setRejectType(DEFAULT_REJECT_TYPE);
    setMode('view');
  };

  return (
    <div className={`card-item ${card.status}`}>
      <div className="card-status-indicator" style={{ backgroundColor: statusColor(card.status) }}>
        {card.status}
      </div>

      {mode === 'editing' ? (
        <div className="card-edit-form">
          <label>
            Question:
            <textarea value={editFront} onChange={(e) => setEditFront(e.target.value)} rows={3} />
          </label>
          <label>
            Answer:
            <textarea value={editBack} onChange={(e) => setEditBack(e.target.value)} rows={3} />
          </label>
          <div className="edit-actions">
            <button className="btn btn-primary" onClick={handleSaveEdit}>Save</button>
            <button className="btn btn-secondary" onClick={handleCancelEdit}>Cancel</button>
          </div>
        </div>
      ) : mode === 'rejecting' ? (
        <div className="card-reject-form">
          <label>
            Rejection Type:
            <select value={rejectType} onChange={(e) => setRejectType(e.target.value as RejectionType)}>
              <option value="unclear">Unclear question</option>
              <option value="incorrect">Incorrect information</option>
              <option value="too_complex">Too complex</option>
              <option value="duplicate">Duplicate</option>
              <option value="other">Other</option>
            </select>
          </label>
          <label>
            Reason (for LLM to learn):
            <textarea
              value={rejectReason}
              onChange={(e) => setRejectReason(e.target.value)}
              placeholder="Explain why this card should be improved..."
              rows={3}
            />
          </label>
          <div className="reject-actions">
            <button className="btn btn-danger" onClick={handleReject} disabled={!rejectReason.trim()}>
              Reject
            </button>
            <button className="btn btn-secondary" onClick={handleCancelReject}>Cancel</button>
          </div>
        </div>
      ) : (
        <>
          <div className="card-content">
            <div className="card-front"><strong>Q:</strong> {renderWithImages(card.front, sessionId)}</div>
            <div className="card-back"><strong>A:</strong> {renderWithImages(card.back, sessionId)}</div>
            {card.tags.length > 0 && (
              <div className="card-tags">
                {card.tags.map((tag, i) => <span key={i} className="tag">{tag}</span>)}
              </div>
            )}
          </div>

          <div className="card-actions">
            {card.status === 'pending' && (
              <>
                <button className="btn btn-success" onClick={() => onApprove(card.id)}>Approve</button>
                <button className="btn btn-danger" onClick={() => setMode('rejecting')}>Reject</button>
                <button className="btn btn-secondary" onClick={() => setMode('editing')}>Edit</button>
              </>
            )}
            {card.status === 'rejected' && (
              <>
                <button className="btn btn-success" onClick={() => onApprove(card.id)}>Approve</button>
                <button className="btn btn-primary" onClick={() => onAutoCorrect(card.id)}>Auto-Correct</button>
                <button className="btn btn-secondary" onClick={() => setMode('editing')}>Edit Manually</button>
              </>
            )}
            {(card.status === 'approved' || card.status === 'edited') && (
              <>
                <button className="btn btn-danger" onClick={() => setMode('rejecting')}>Reject</button>
                <button className="btn btn-secondary" onClick={() => setMode('editing')}>Edit</button>
              </>
            )}
          </div>

          {/* R2: per-card Explain affordance. paperId is optional —
              when the card's session isn't yet linked to a Paper the
              panel falls back to cross-library scope. The card-edit
              and reject modes hide this to avoid mode collision. */}
          <ExplainPanel
            cardId={card.id}
            cardFront={card.front}
            cardBack={card.back}
            paperId={paperId}
          />

          {/* R4: per-card "Find related papers" affordance. Scope is
              always cross-library (top-3 papers across the whole
              corpus), so no paperId prop. Sibling of ExplainPanel —
              both hidden in edit/reject modes for the same reason. */}
          <RelatedPapersChip
            cardFront={card.front}
            cardBack={card.back}
          />
        </>
      )}
    </div>
  );
}
