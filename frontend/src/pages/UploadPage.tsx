import { useState, useCallback } from 'react';
import { useMutation } from '@tanstack/react-query';
import { useNavigate } from 'react-router-dom';
import { sessionsApi } from '../api/client';
import type { PDFPreviewResponse, MarkdownPreviewResponse } from '../types';
import { ErrorBanner } from '../components/ErrorBanner';
import { PdfPreviewStep } from './upload/PdfPreviewStep';
import { MarkdownPreviewStep } from './upload/MarkdownPreviewStep';

type UploadStep = 'upload' | 'preview' | 'generating';
type FileType = 'pdf' | 'markdown';

export default function UploadPage() {
  const navigate = useNavigate();
  const [file, setFile] = useState<File | null>(null);
  const [fileType, setFileType] = useState<FileType>('pdf');
  const [llmProvider, setLlmProvider] = useState('anthropic');
  const [isDragging, setIsDragging] = useState(false);
  const [step, setStep] = useState<UploadStep>('upload');
  const [pdfPreview, setPdfPreview] = useState<PDFPreviewResponse | null>(null);
  const [markdownPreview, setMarkdownPreview] = useState<MarkdownPreviewResponse | null>(null);
  const [selectedPages, setSelectedPages] = useState<Set<number>>(new Set());
  const [useNativePdf, setUseNativePdf] = useState(true);

  const uploadPdfPreviewMutation = useMutation({
    mutationFn: (f: File) => sessionsApi.uploadPreview(f, llmProvider, true),
    onSuccess: (response) => {
      const previewData = response.data as PDFPreviewResponse;
      setPdfPreview(previewData);
      setSelectedPages(new Set(Array.from({ length: previewData.page_count }, (_, i) => i)));
      setStep('preview');
    },
  });

  const uploadMarkdownPreviewMutation = useMutation({
    mutationFn: (f: File) => sessionsApi.uploadMarkdownPreview(f, 'anthropic'),
    onSuccess: (response) => {
      const previewData = response.data as MarkdownPreviewResponse;
      setMarkdownPreview(previewData);
      setStep('preview');
    },
  });

  const startGenerationMutation = useMutation({
    mutationFn: ({ sessionId, pageIndices, useNativePdf: native }: {
      sessionId: number;
      pageIndices: number[] | null;
      useNativePdf: boolean;
    }) => sessionsApi.startGeneration(sessionId, pageIndices, native),
    onSuccess: (response) => {
      navigate(`/review/${response.data.id}`);
    },
  });

  const uploadMutation = useMutation({
    mutationFn: (f: File) => sessionsApi.upload(f, llmProvider),
    onSuccess: (response) => {
      navigate(`/review/${response.data.id}`);
    },
  });

  const detectFileType = (f: File): FileType => {
    const extension = f.name.toLowerCase().split('.').pop();
    if (extension === 'zip') return 'markdown';
    return 'pdf';
  };

  const handleDrop = useCallback((e: React.DragEvent) => {
    e.preventDefault();
    setIsDragging(false);
    const droppedFile = e.dataTransfer.files[0];
    if (droppedFile) {
      const type = detectFileType(droppedFile);
      if (type === 'pdf' && droppedFile.type !== 'application/pdf') return;
      setFile(droppedFile);
      setFileType(type);
      if (type === 'markdown') {
        setLlmProvider('anthropic');
      }
    }
  }, []);

  const handleDragOver = useCallback((e: React.DragEvent) => {
    e.preventDefault();
    setIsDragging(true);
  }, []);

  const handleDragLeave = useCallback((e: React.DragEvent) => {
    e.preventDefault();
    setIsDragging(false);
  }, []);

  const handleFileSelect = (e: React.ChangeEvent<HTMLInputElement>) => {
    const selectedFile = e.target.files?.[0];
    if (selectedFile) {
      const type = detectFileType(selectedFile);
      setFile(selectedFile);
      setFileType(type);
      if (type === 'markdown') {
        setLlmProvider('anthropic');
      }
    }
  };

  const handleUploadPreview = () => {
    if (file) {
      if (fileType === 'markdown') {
        uploadMarkdownPreviewMutation.mutate(file);
      } else {
        uploadPdfPreviewMutation.mutate(file);
      }
    }
  };

  const handleQuickUpload = () => {
    if (file && fileType === 'pdf') {
      uploadMutation.mutate(file);
    }
  };

  const handleStartGeneration = () => {
    if (fileType === 'markdown' && markdownPreview) {
      startGenerationMutation.mutate({
        sessionId: markdownPreview.session_id,
        pageIndices: null,
        useNativePdf: false,
      });
    } else if (pdfPreview) {
      const pageIndices = selectedPages.size === pdfPreview.page_count
        ? null
        : Array.from(selectedPages).sort((a, b) => a - b);

      startGenerationMutation.mutate({
        sessionId: pdfPreview.session_id,
        pageIndices,
        useNativePdf,
      });
    }
  };

  const togglePage = (pageIndex: number) => {
    const newSelected = new Set(selectedPages);
    if (newSelected.has(pageIndex)) {
      newSelected.delete(pageIndex);
    } else {
      newSelected.add(pageIndex);
    }
    setSelectedPages(newSelected);
  };

  const selectAllPages = () => {
    if (pdfPreview) {
      setSelectedPages(new Set(Array.from({ length: pdfPreview.page_count }, (_, i) => i)));
    }
  };

  const deselectAllPages = () => {
    setSelectedPages(new Set());
  };

  const handleBack = () => {
    setStep('upload');
    setPdfPreview(null);
    setMarkdownPreview(null);
    setSelectedPages(new Set());
  };

  if (step === 'preview' && markdownPreview) {
    return (
      <MarkdownPreviewStep
        markdownPreview={markdownPreview}
        isStarting={startGenerationMutation.isPending}
        isError={startGenerationMutation.isError}
        errorMessage={startGenerationMutation.error}
        onBack={handleBack}
        onStartGeneration={handleStartGeneration}
      />
    );
  }

  if (step === 'preview' && pdfPreview) {
    return (
      <PdfPreviewStep
        pdfPreview={pdfPreview}
        selectedPages={selectedPages}
        llmProvider={llmProvider}
        useNativePdf={useNativePdf}
        isStarting={startGenerationMutation.isPending}
        isError={startGenerationMutation.isError}
        errorMessage={startGenerationMutation.error}
        onBack={handleBack}
        onTogglePage={togglePage}
        onSelectAll={selectAllPages}
        onDeselectAll={deselectAllPages}
        onProviderChange={setLlmProvider}
        onUseNativePdfChange={setUseNativePdf}
        onStartGeneration={handleStartGeneration}
      />
    );
  }

  const isLoading =
    uploadPdfPreviewMutation.isPending || uploadMarkdownPreviewMutation.isPending;
  const hasError =
    uploadPdfPreviewMutation.isError ||
    uploadMarkdownPreviewMutation.isError ||
    uploadMutation.isError;
  const errorMessage =
    uploadPdfPreviewMutation.error ||
    uploadMarkdownPreviewMutation.error ||
    uploadMutation.error;

  return (
    <div className="upload-page">
      <h2>Upload Document</h2>
      <p className="upload-description">
        Upload a PDF document or a ZIP file containing markdown with images.
        For markdown, create a ZIP with your .md file and an images folder.
      </p>

      <div
        className={`drop-zone ${isDragging ? 'dragging' : ''} ${file ? 'has-file' : ''}`}
        onDrop={handleDrop}
        onDragOver={handleDragOver}
        onDragLeave={handleDragLeave}
      >
        {file ? (
          <div className="file-info">
            <span className="file-icon">{fileType === 'markdown' ? '📝' : '📄'}</span>
            <span className="file-name">{file.name}</span>
            <span className="file-size">({(file.size / 1024 / 1024).toFixed(2)} MB)</span>
            <span className="file-type-badge">
              {fileType === 'markdown' ? 'Markdown ZIP' : 'PDF'}
            </span>
            <button
              className="btn btn-small"
              onClick={() => {
                setFile(null);
                setFileType('pdf');
              }}
            >
              Remove
            </button>
          </div>
        ) : (
          <>
            <span className="upload-icon">📁</span>
            <p>Drag and drop a PDF or ZIP file here, or click to select</p>
            <p className="upload-hint">PDF for documents, ZIP for markdown with images</p>
            <input
              type="file"
              accept=".pdf,.zip"
              aria-label="Upload PDF or ZIP file"
              onChange={handleFileSelect}
              className="file-input"
            />
          </>
        )}
      </div>

      <div className="upload-options">
        <label className="option-label">
          <span>LLM Provider:</span>
          <select
            value={llmProvider}
            onChange={(e) => setLlmProvider(e.target.value)}
            className="select-input"
            disabled={fileType === 'markdown'}
          >
            <option value="anthropic">Anthropic (Claude) - Native PDF</option>
            <option value="openai">OpenAI (GPT-4) - Text Extraction</option>
          </select>
        </label>
        {fileType === 'markdown' && (
          <p className="info-text">
            Markdown with images requires Claude (Anthropic) for multimodal processing.
          </p>
        )}
      </div>

      <div className="upload-actions">
        <button
          className="btn btn-primary btn-large"
          onClick={handleUploadPreview}
          disabled={!file || isLoading}
        >
          {isLoading ? 'Uploading...' : 'Upload & Preview'}
        </button>
        {fileType === 'pdf' && (
          <button
            className="btn btn-secondary btn-large"
            onClick={handleQuickUpload}
            disabled={!file || uploadMutation.isPending}
          >
            {uploadMutation.isPending ? 'Uploading...' : 'Quick Generate (All Pages)'}
          </button>
        )}
      </div>

      {hasError && (
        <ErrorBanner message={`Error uploading file: ${String(errorMessage)}`} variant="error" />
      )}
    </div>
  );
}
