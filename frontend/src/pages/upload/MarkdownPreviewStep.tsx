import type { MarkdownPreviewResponse } from '../../types';
import { ErrorBanner } from '../../components/ErrorBanner';

interface Props {
  markdownPreview: MarkdownPreviewResponse;
  isStarting: boolean;
  isError: boolean;
  errorMessage: unknown;
  onBack: () => void;
  onStartGeneration: () => void;
}

// Markdown ZIP preview step. Companion to PdfPreviewStep, kept in its own
// file for the same line-count discipline.
export function MarkdownPreviewStep({
  markdownPreview,
  isStarting,
  isError,
  errorMessage,
  onBack,
  onStartGeneration,
}: Props) {
  return (
    <div className="upload-page">
      <div className="preview-header">
        <button className="btn btn-secondary" onClick={onBack}>&larr; Back</button>
        <h2>Markdown Preview</h2>
      </div>

      <div className="pdf-info">
        <p><strong>File:</strong> {markdownPreview.filename}</p>
        {markdownPreview.title && <p><strong>Title:</strong> {markdownPreview.title}</p>}
        <p><strong>Images:</strong> {markdownPreview.image_count}</p>
      </div>

      <div className="markdown-preview-content">
        <h3>Content Preview:</h3>
        <pre className="content-preview">{markdownPreview.content_preview}</pre>
      </div>

      {markdownPreview.images.length > 0 && (
        <div className="image-list">
          <h3>Images ({markdownPreview.images.length}):</h3>
          <ul>
            {markdownPreview.images.slice(0, 10).map((img, idx) => (
              <li key={idx}>{img}</li>
            ))}
            {markdownPreview.images.length > 10 && (
              <li>... and {markdownPreview.images.length - 10} more</li>
            )}
          </ul>
        </div>
      )}

      <div className="generation-options">
        <p className="info-text">
          Markdown with images requires Claude (Anthropic) for multimodal processing.
        </p>
      </div>

      <div className="upload-actions">
        <button
          className="btn btn-primary btn-large"
          onClick={onStartGeneration}
          disabled={isStarting}
        >
          {isStarting ? 'Starting...' : 'Generate Cards from Markdown'}
        </button>
      </div>

      {isError && (
        // Cycle 1 Finding #1 — same banner-unification fix as PdfPreviewStep.
        <ErrorBanner
          message={`Error starting generation: ${String(errorMessage)}`}
          variant="error"
        />
      )}
    </div>
  );
}
