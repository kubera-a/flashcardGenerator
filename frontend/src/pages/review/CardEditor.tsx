import { useState } from 'react';
import type { Card, RejectionType } from '../../types';
import { renderWithImages } from './renderWithImages';

// Single-card editor. Owns the local "is editing / is rejecting" UI state and
// the draft text/reason values; flushes changes upward through the callbacks.
// Routing-level state (filter, current sessionId) stays in ReviewPage.

interface Props {
  card: Card;
  sessionId: number;
  onApprove: (id: number) => void;
  onReject: (id: number, reason: string, type: RejectionType) => void;
  onEdit: (id: number, front: string, back: string) => void;
  onAutoCorrect: (id: number) => void;
}

function statusColor(status: string): string {
  switch (status) {
    case 'approved': return '#10b981';
    case 'rejected': return '#ef4444';
    case 'edited': return '#3b82f6';
    default: return '#6b7280';
  }
}

export function CardEditor({ card, sessionId, onApprove, onReject, onEdit, onAutoCorrect }: Props) {
  const [isEditing, setIsEditing] = useState(false);
  const [isRejecting, setIsRejecting] = useState(false);
  const [editFront, setEditFront] = useState(card.front);
  const [editBack, setEditBack] = useState(card.back);
  const [rejectReason, setRejectReason] = useState('');
  const [rejectType, setRejectType] = useState<RejectionType>('unclear');

  const handleSaveEdit = () => {
    onEdit(card.id, editFront, editBack);
    setIsEditing(false);
  };

  const handleReject = () => {
    if (rejectReason.trim()) {
      onReject(card.id, rejectReason, rejectType);
      setIsRejecting(false);
      setRejectReason('');
    }
  };

  return (
    <div className={`card-item ${card.status}`}>
      <div className="card-status-indicator" style={{ backgroundColor: statusColor(card.status) }}>
        {card.status}
      </div>

      {isEditing ? (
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
            <button className="btn btn-secondary" onClick={() => setIsEditing(false)}>Cancel</button>
          </div>
        </div>
      ) : isRejecting ? (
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
            <button className="btn btn-secondary" onClick={() => setIsRejecting(false)}>Cancel</button>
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
                <button className="btn btn-danger" onClick={() => setIsRejecting(true)}>Reject</button>
                <button className="btn btn-secondary" onClick={() => setIsEditing(true)}>Edit</button>
              </>
            )}
            {card.status === 'rejected' && (
              <>
                <button className="btn btn-success" onClick={() => onApprove(card.id)}>Approve</button>
                <button className="btn btn-primary" onClick={() => onAutoCorrect(card.id)}>Auto-Correct</button>
                <button className="btn btn-secondary" onClick={() => setIsEditing(true)}>Edit Manually</button>
              </>
            )}
            {(card.status === 'approved' || card.status === 'edited') && (
              <>
                <button className="btn btn-danger" onClick={() => setIsRejecting(true)}>Reject</button>
                <button className="btn btn-secondary" onClick={() => setIsEditing(true)}>Edit</button>
              </>
            )}
          </div>
        </>
      )}
    </div>
  );
}
