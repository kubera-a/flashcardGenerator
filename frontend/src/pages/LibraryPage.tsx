import { useEffect, useRef, useState } from 'react';
import {
  useMutation,
  useQuery,
  useQueryClient,
} from '@tanstack/react-query';
import { useNavigate } from 'react-router-dom';
import { papersApi } from '../api/client';
import { ErrorBanner } from '../components/ErrorBanner';

// LibraryPage — R1 surface listing the user's uploaded papers + .bib
// references. The single page covers four jobs:
//
//   1. Browse: paginated list, search-as-you-type (debounced 300ms),
//      source filter (Upload / Bib / All).
//   2. Add: file picker for PDFs and .bib uploads; textarea for raw
//      BibTeX pasted in.
//   3. Inspect: per-paper "Open" navigates to /library/:paper_id (the
//      detail page is stubbed in R1; it'll fill in in R3 per
//      RAG-DECISIONS.md §6).
//   4. Remove: per-paper Delete with browser confirm. Cascade is
//      backend-side (chunks via FK, embeddings via trigger).
//
// Architectural notes:
// - Query key composes (`papers`, search, source, page) so changing
//   any filter triggers a fresh fetch.
// - Debounce is hand-rolled via setTimeout + cleanup; no lodash dep.
// - <ErrorBanner> surfaces mutation errors above the list rather
//   than per-card, matching M7's pattern.

interface EmbeddingStatusSummary {
  pending: number;
  ready: number;
  failed: number;
}

interface Paper {
  id: number;
  title: string;
  authors: string | null;
  year: number | null;
  source: string;
  chunks_count: number;
  embedding_status_summary: EmbeddingStatusSummary;
  created_at: string;
}

interface PaperListResponse {
  items: Paper[];
  total: number;
  page: number;
  page_size: number;
}

const PAGE_SIZE = 20;

/** 300ms debounce on the raw search input. */
function useDebouncedValue<T>(value: T, delay = 300): T {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const id = setTimeout(() => setDebounced(value), delay);
    return () => clearTimeout(id);
  }, [value, delay]);
  return debounced;
}

function SourceBadge({ source }: { source: string }) {
  // Map of source → display color. Inline rather than CSS-module so a
  // future source ('zotero' in v1.5) just adds a key here.
  const colors: Record<string, string> = {
    upload: '#3b82f6',
    bib: '#a855f7',
    manual: '#6b7280',
  };
  const bg = colors[source] || '#6b7280';
  return (
    <span
      className="source-badge"
      style={{
        backgroundColor: bg,
        color: 'white',
        padding: '2px 8px',
        borderRadius: '4px',
        fontSize: '12px',
        textTransform: 'uppercase',
      }}
    >
      {source}
    </span>
  );
}

function PaperCard({
  paper,
  onDelete,
}: {
  paper: Paper;
  onDelete: (id: number) => void;
}) {
  const navigate = useNavigate();
  const { ready, failed, pending } = paper.embedding_status_summary;

  const handleDelete = () => {
    if (window.confirm(`Delete "${paper.title}"? This cannot be undone.`)) {
      onDelete(paper.id);
    }
  };

  return (
    <div
      className="paper-card"
      style={{
        border: '1px solid #e5e7eb',
        borderRadius: '8px',
        padding: '16px',
        marginBottom: '12px',
        backgroundColor: 'white',
      }}
    >
      <div
        style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start' }}
      >
        <div style={{ flex: 1 }}>
          <h3 style={{ margin: '0 0 4px 0' }}>{paper.title}</h3>
          <div style={{ color: '#6b7280', fontSize: '14px', marginBottom: '8px' }}>
            {paper.authors || 'Unknown author'}
            {paper.year ? ` · ${paper.year}` : ''}
          </div>
          <div style={{ display: 'flex', gap: '12px', alignItems: 'center' }}>
            <SourceBadge source={paper.source} />
            <span style={{ fontSize: '14px', color: '#6b7280' }}>
              {paper.chunks_count} chunk{paper.chunks_count === 1 ? '' : 's'}
            </span>
            {(failed > 0 || pending > 0) && (
              <span
                style={{
                  fontSize: '12px',
                  color: failed > 0 ? '#ef4444' : '#f59e0b',
                }}
              >
                {failed > 0 && `${failed} failed`}
                {failed > 0 && pending > 0 && ' · '}
                {pending > 0 && `${pending} pending`}
              </span>
            )}
            {ready > 0 && failed === 0 && pending === 0 && (
              <span style={{ fontSize: '12px', color: '#10b981' }}>
                {ready} ready
              </span>
            )}
          </div>
        </div>
        <div style={{ display: 'flex', gap: '8px' }}>
          <button
            type="button"
            className="btn btn-secondary"
            onClick={() => navigate(`/library/${paper.id}`)}
          >
            Open
          </button>
          <button
            type="button"
            className="btn btn-danger"
            onClick={handleDelete}
          >
            Delete
          </button>
        </div>
      </div>
    </div>
  );
}

export default function LibraryPage() {
  const [search, setSearch] = useState('');
  const [source, setSource] = useState('');
  const [page, setPage] = useState(1);
  const [bibText, setBibText] = useState('');
  const [error, setError] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);

  const debouncedSearch = useDebouncedValue(search, 300);
  const queryClient = useQueryClient();

  // Filter-change handlers reset to page 1 inline (rather than via
  // useEffect, which the React Hooks lint rule discourages). Otherwise
  // the user lands on page 3 of a now-smaller filtered set and sees
  // an empty list with no indication why.
  const handleSearchChange = (next: string) => {
    setSearch(next);
    setPage(1);
  };
  const handleSourceChange = (next: string) => {
    setSource(next);
    setPage(1);
  };

  const {
    data,
    isLoading,
    isError: queryError,
  } = useQuery<PaperListResponse>({
    queryKey: ['papers', debouncedSearch, source, page],
    queryFn: async () => {
      const params: Record<string, string | number> = {
        page,
        page_size: PAGE_SIZE,
      };
      if (debouncedSearch) params.search = debouncedSearch;
      if (source) params.source = source;
      const resp = await papersApi.list(params);
      return resp.data;
    },
  });

  // CRITIQUE-r1-cycle2.md #C2-3 (Cycle 2 fix): hoist the
  // parse_warnings surfacing logic into a single helper so BOTH
  // upload paths surface warnings — the textarea (papersApi.uploadBib)
  // AND the file picker (papersApi.upload with a .bib file). Cycle 1's
  // #2 fix only wired warnings on the textarea path; a user picking a
  // .bib via the file input silently dropped warnings.
  //
  // The response shape is polymorphic: PaperResponse (PDF/JSON paths)
  // OR PaperBibUploadResponse (.bib path). We probe for the bib-shape
  // fields and only surface warnings when present.
  const surfaceUploadResponse = (resp: { data: unknown }): void => {
    const data = resp.data as {
      items?: unknown[];
      total?: number;
      parse_warnings?: string[];
    };
    const warnings = data.parse_warnings ?? [];
    if (warnings.length > 0) {
      setError(
        `Imported ${data.total ?? 0} paper${data.total === 1 ? '' : 's'}; ` +
          `${warnings.length} entr${warnings.length === 1 ? 'y' : 'ies'} skipped: ` +
          warnings.join('; '),
      );
    } else {
      setError(null);
    }
  };

  const uploadMutation = useMutation({
    mutationFn: (file: File) => papersApi.upload(file),
    onSuccess: (resp) => {
      queryClient.invalidateQueries({ queryKey: ['papers'] });
      if (fileInputRef.current) {
        fileInputRef.current.value = '';
      }
      surfaceUploadResponse(resp);
    },
    onError: (err: Error) => {
      setError(`Upload failed: ${err.message}`);
    },
  });

  const uploadBibMutation = useMutation({
    mutationFn: (text: string) => papersApi.uploadBib(text),
    onSuccess: (resp) => {
      queryClient.invalidateQueries({ queryKey: ['papers'] });
      setBibText('');
      surfaceUploadResponse(resp);
    },
    onError: (err: Error) => {
      setError(`Bib upload failed: ${err.message}`);
    },
  });

  const deleteMutation = useMutation({
    mutationFn: (id: number) => papersApi.delete(id),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['papers'] });
      setError(null);
    },
    onError: (err: Error) => {
      setError(`Delete failed: ${err.message}`);
    },
  });

  const handleFileChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (file) {
      uploadMutation.mutate(file);
    }
  };

  const handleBibSubmit = () => {
    if (bibText.trim()) {
      uploadBibMutation.mutate(bibText);
    }
  };

  const totalPages = data ? Math.ceil(data.total / PAGE_SIZE) : 1;
  const isUploading = uploadMutation.isPending || uploadBibMutation.isPending;

  return (
    <div className="library-page">
      <h1>Library</h1>

      {error && (
        <ErrorBanner
          message={error}
          variant="error"
          onDismiss={() => setError(null)}
        />
      )}

      <section
        style={{
          backgroundColor: '#f9fafb',
          padding: '16px',
          borderRadius: '8px',
          marginBottom: '24px',
        }}
      >
        <h2 style={{ marginTop: 0 }}>Add to library</h2>
        <div style={{ marginBottom: '12px' }}>
          <label
            htmlFor="paper-upload"
            style={{ display: 'block', marginBottom: '4px', fontWeight: 500 }}
          >
            Upload PDF or .bib file
          </label>
          <input
            id="paper-upload"
            ref={fileInputRef}
            type="file"
            accept=".pdf,.bib,application/pdf,text/x-bibtex"
            aria-label="Upload PDF or bib file"
            onChange={handleFileChange}
            disabled={isUploading}
          />
        </div>
        <div>
          <label
            htmlFor="bib-text"
            style={{ display: 'block', marginBottom: '4px', fontWeight: 500 }}
          >
            Or paste BibTeX
          </label>
          <textarea
            id="bib-text"
            aria-label="Paste BibTeX entries"
            value={bibText}
            onChange={(e) => setBibText(e.target.value)}
            placeholder="@article{...}"
            rows={4}
            style={{ width: '100%', fontFamily: 'monospace' }}
            disabled={isUploading}
          />
          <button
            type="button"
            className="btn btn-primary"
            onClick={handleBibSubmit}
            disabled={!bibText.trim() || isUploading}
            style={{ marginTop: '8px' }}
          >
            {uploadBibMutation.isPending ? 'Uploading…' : 'Add BibTeX'}
          </button>
        </div>
      </section>

      <section style={{ display: 'flex', gap: '12px', marginBottom: '16px' }}>
        <input
          type="search"
          placeholder="Search title or authors"
          aria-label="Search papers"
          value={search}
          onChange={(e) => handleSearchChange(e.target.value)}
          style={{ flex: 1, padding: '8px' }}
        />
        <select
          aria-label="Filter by source"
          value={source}
          onChange={(e) => handleSourceChange(e.target.value)}
          style={{ padding: '8px' }}
        >
          <option value="">All sources</option>
          <option value="upload">Upload</option>
          <option value="bib">Bib</option>
          <option value="manual">Manual</option>
        </select>
      </section>

      {isLoading && <div>Loading papers…</div>}
      {queryError && (
        <ErrorBanner message="Failed to load papers" variant="error" />
      )}
      {!isLoading && !queryError && data && data.items.length === 0 && (
        <div
          style={{
            textAlign: 'center',
            padding: '48px',
            color: '#6b7280',
          }}
        >
          {debouncedSearch || source
            ? 'No papers match your filters.'
            : 'No papers yet. Upload a PDF or paste a BibTeX entry to get started.'}
        </div>
      )}
      {data && data.items.length > 0 && (
        <>
          <div style={{ marginBottom: '12px', color: '#6b7280', fontSize: '14px' }}>
            {data.total} paper{data.total === 1 ? '' : 's'}
          </div>
          {data.items.map((paper) => (
            <PaperCard
              key={paper.id}
              paper={paper}
              onDelete={(id) => deleteMutation.mutate(id)}
            />
          ))}
          {totalPages > 1 && (
            <div
              style={{
                display: 'flex',
                gap: '8px',
                justifyContent: 'center',
                marginTop: '16px',
              }}
            >
              <button
                type="button"
                className="btn"
                onClick={() => setPage((p) => Math.max(1, p - 1))}
                disabled={page <= 1}
              >
                Previous
              </button>
              <span style={{ padding: '8px' }}>
                Page {page} of {totalPages}
              </span>
              <button
                type="button"
                className="btn"
                onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
                disabled={page >= totalPages}
              >
                Next
              </button>
            </div>
          )}
        </>
      )}
    </div>
  );
}
