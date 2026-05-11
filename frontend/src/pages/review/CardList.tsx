import type { Card, RejectionType } from '../../types';
import { CardEditor } from './CardEditor';

interface Props {
  cards: Card[] | undefined;
  cardsLoading: boolean;
  sessionId: number;
  // R2: paperId is forwarded to each CardEditor so the Explain
  // panel can scope its retrieval. Null when the session is not
  // yet linked to a Paper.
  paperId?: number | null;
  filter: string;
  onFilterChange: (next: string) => void;
  onApprove: (id: number) => void;
  onReject: (id: number, reason: string, type: RejectionType) => void;
  onEdit: (id: number, front: string, back: string) => void;
  onAutoCorrect: (id: number) => void;
}

// Filter dropdown + the list of cards. ReviewPage owns the filter state and
// query so this component stays a leaf.
export function CardList({
  cards,
  cardsLoading,
  sessionId,
  paperId = null,
  filter,
  onFilterChange,
  onApprove,
  onReject,
  onEdit,
  onAutoCorrect,
}: Props) {
  return (
    <>
      <div className="filter-bar">
        <label>Filter:</label>
        <select value={filter} onChange={(e) => onFilterChange(e.target.value)}>
          <option value="all">All Cards</option>
          <option value="pending">Pending</option>
          <option value="approved">Approved</option>
          <option value="rejected">Rejected</option>
          <option value="edited">Edited</option>
        </select>
      </div>

      {cardsLoading ? (
        <div className="loading">Loading cards...</div>
      ) : cards?.length === 0 ? (
        <div className="empty-state">
          <p>No cards match the current filter.</p>
        </div>
      ) : (
        <div className="cards-list">
          {cards?.map((card) => (
            <CardEditor
              key={card.id}
              card={card}
              sessionId={sessionId}
              paperId={paperId}
              onApprove={onApprove}
              onReject={onReject}
              onEdit={onEdit}
              onAutoCorrect={onAutoCorrect}
            />
          ))}
        </div>
      )}
    </>
  );
}
