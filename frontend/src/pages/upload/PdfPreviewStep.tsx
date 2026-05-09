import type { PDFPreviewResponse, PDFPageThumbnail } from '../../types';
import { ErrorBanner } from '../../components/ErrorBanner';

interface Props {
  pdfPreview: PDFPreviewResponse;
  selectedPages: Set<number>;
  llmProvider: string;
  useNativePdf: boolean;
  isStarting: boolean;
  isError: boolean;
  errorMessage: unknown;
  onBack: () => void;
  onTogglePage: (pageIndex: number) => void;
  onSelectAll: () => void;
  onDeselectAll: () => void;
  onProviderChange: (next: string) => void;
  onUseNativePdfChange: (next: boolean) => void;
  onStartGeneration: () => void;
}

// PDF page-selection step. Pulled out of UploadPage so the page file stays
// under M7's 350-line cap.
export function PdfPreviewStep({
  pdfPreview,
  selectedPages,
  llmProvider,
  useNativePdf,
  isStarting,
  isError,
  errorMessage,
  onBack,
  onTogglePage,
  onSelectAll,
  onDeselectAll,
  onProviderChange,
  onUseNativePdfChange,
  onStartGeneration,
}: Props) {
  return (
    <div className="upload-page">
      <div className="preview-header">
        <button className="btn btn-secondary" onClick={onBack}>&larr; Back</button>
        <h2>Select Pages</h2>
      </div>

      <div className="pdf-info">
        <p><strong>File:</strong> {pdfPreview.filename}</p>
        <p><strong>Pages:</strong> {pdfPreview.page_count}</p>
        <p><strong>Size:</strong> {(pdfPreview.file_size / 1024 / 1024).toFixed(2)} MB</p>
        {pdfPreview.title && <p><strong>Title:</strong> {pdfPreview.title}</p>}
        {pdfPreview.author && <p><strong>Author:</strong> {pdfPreview.author}</p>}
      </div>

      <div className="page-selection-controls">
        <button className="btn btn-small" onClick={onSelectAll}>Select All</button>
        <button className="btn btn-small" onClick={onDeselectAll}>Deselect All</button>
        <span className="selected-count">
          {selectedPages.size} of {pdfPreview.page_count} pages selected
        </span>
      </div>

      <div className="page-grid">
        {pdfPreview.thumbnails.map((thumb: PDFPageThumbnail) => (
          <div
            key={thumb.page_index}
            className={`page-thumbnail ${selectedPages.has(thumb.page_index) ? 'selected' : ''}`}
            onClick={() => onTogglePage(thumb.page_index)}
          >
            {thumb.thumbnail ? (
              <img src={thumb.thumbnail} alt={`Page ${thumb.page_index + 1}`} />
            ) : (
              <div className="thumbnail-placeholder">Page {thumb.page_index + 1}</div>
            )}
            <div className="page-number">Page {thumb.page_index + 1}</div>
            <div className="page-checkbox">
              {selectedPages.has(thumb.page_index) ? '✓' : ''}
            </div>
          </div>
        ))}
      </div>

      <div className="generation-options">
        <label className="option-label">
          <span>LLM Provider:</span>
          <select
            value={llmProvider}
            onChange={(e) => onProviderChange(e.target.value)}
            className="select-input"
          >
            <option value="anthropic">Anthropic (Claude) - Native PDF</option>
            <option value="openai">OpenAI (GPT-4) - Text Extraction</option>
          </select>
        </label>

        {llmProvider === 'anthropic' && (
          <label className="checkbox-label">
            <input
              type="checkbox"
              checked={useNativePdf}
              onChange={(e) => onUseNativePdfChange(e.target.checked)}
            />
            <span>Use Claude's native PDF support (recommended)</span>
          </label>
        )}
      </div>

      <div className="upload-actions">
        <button
          className="btn btn-primary btn-large"
          onClick={onStartGeneration}
          disabled={selectedPages.size === 0 || isStarting}
        >
          {isStarting ? 'Starting...' : `Generate Cards from ${selectedPages.size} Pages`}
        </button>
      </div>

      {isError && (
        // Cycle 1 Finding #1 — replace legacy `error-message` div with the
        // shared `ErrorBanner` for consistent role=alert + variant styling.
        <ErrorBanner
          message={`Error starting generation: ${String(errorMessage)}`}
          variant="error"
        />
      )}
    </div>
  );
}
