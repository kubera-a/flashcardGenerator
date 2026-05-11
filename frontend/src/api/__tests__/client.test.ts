import { beforeAll, describe, expect, it, vi } from 'vitest';
import axios, { type CreateAxiosDefaults } from 'axios';
import { sessionsApi, cardsApi, imagesApi, ragApi } from '../client';

// `vi.mock` factories run before any module-level code, so we use
// `vi.hoisted` to construct the shared mock instance early enough that
// the factory can return it. The `client` module calls `axios.create(...)`
// at import time, so the mocked instance has to be ready before that.
const { mockInstance } = vi.hoisted(() => ({
  mockInstance: {
    get: vi.fn(),
    post: vi.fn(),
    patch: vi.fn(),
    delete: vi.fn(),
  },
}));

// Use `importActual` so named exports (AxiosError, isAxiosError, ...) survive
// the mock — only `default.create` is overridden (Finding #13). This is
// future-proof against client.ts later importing typed-error helpers.
vi.mock('axios', async () => {
  const actual = await vi.importActual<typeof import('axios')>('axios');
  return {
    ...actual,
    default: {
      ...actual.default,
      create: vi.fn(() => mockInstance),
    },
  };
});

// Capture the args `axios.create` was called with at module load. `mockReset`
// (set globally in vitest.config) clears mock state before every test, so by
// the time any `it` runs the recorded call would be gone — beforeAll runs
// once, before any per-test reset.
//
// Use `CreateAxiosDefaults` (not `AxiosRequestConfig`) — `axios.create` accepts
// the per-method `HeadersDefaults` shape, which `AxiosRequestConfig` does not.
let createCallArgs: CreateAxiosDefaults | undefined;
let createCallCount = 0;
beforeAll(() => {
  const calls = vi.mocked(axios.create).mock.calls;
  createCallCount = calls.length;
  createCallArgs = calls[0]?.[0];
});

// NOTE: Per-describe `mockReset` boilerplate removed (Cycle 1 Finding #4) —
// vitest.config now sets `mockReset: true` globally.

describe('axios.create configuration', () => {
  // Cycle 1 Finding #3 — close the loop on the `vi.hoisted` setup by asserting
  // the module-load behaviour we worked so hard to mock.
  it('creates exactly one axios instance with the API base URL and JSON default header', () => {
    // Cycle 2 Finding #8 — pin the call count so a regression that
    // re-instantiates axios (e.g., for a separate auth client) is caught.
    expect(createCallCount).toBe(1);
    expect(createCallArgs).toBeDefined();
    expect(createCallArgs).toEqual(
      expect.objectContaining({
        baseURL: expect.stringMatching(/\/api\/v1$/),
        headers: expect.objectContaining({ 'Content-Type': 'application/json' }),
      }),
    );
  });
});

describe('sessionsApi', () => {
  it('list() issues GET /sessions/', async () => {
    mockInstance.get.mockResolvedValueOnce({ data: [] });

    await sessionsApi.list();

    expect(mockInstance.get).toHaveBeenCalledTimes(1);
    expect(mockInstance.get).toHaveBeenCalledWith('/sessions/');
  });

  it('get(id) issues GET /sessions/{id}', async () => {
    mockInstance.get.mockResolvedValueOnce({ data: { id: 7, status: 'ready' } });

    const result = await sessionsApi.get(7);

    expect(mockInstance.get).toHaveBeenCalledWith('/sessions/7');
    expect(result.data.id).toBe(7);
  });

  it('rename(id, name) issues PATCH /sessions/{id}/rename with display_name body', async () => {
    mockInstance.patch.mockResolvedValueOnce({ data: { id: 3 } });

    await sessionsApi.rename(3, 'New Name');

    expect(mockInstance.patch).toHaveBeenCalledWith(
      '/sessions/3/rename',
      { display_name: 'New Name' },
    );
  });

  it('upload(file) posts multipart FormData to /sessions/?llm_provider=...', async () => {
    mockInstance.post.mockResolvedValueOnce({ data: { id: 1 } });
    const file = new File(['pdf'], 'test.pdf', { type: 'application/pdf' });

    await sessionsApi.upload(file, 'anthropic');

    expect(mockInstance.post).toHaveBeenCalledTimes(1);
    const [url, body, config] = mockInstance.post.mock.calls[0];
    expect(url).toBe('/sessions/?llm_provider=anthropic');
    expect(body).toBeInstanceOf(FormData);
    expect((body as FormData).get('file')).toBeInstanceOf(File);
    expect(config).toEqual(
      expect.objectContaining({
        headers: expect.objectContaining({ 'Content-Type': 'multipart/form-data' }),
      }),
    );
  });

  it('startGeneration sends page_indices and use_native_pdf in JSON body', async () => {
    mockInstance.post.mockResolvedValueOnce({ data: { id: 9 } });

    await sessionsApi.startGeneration(9, [0, 2, 5], true);

    expect(mockInstance.post).toHaveBeenCalledWith('/sessions/9/start-generation', {
      page_indices: [0, 2, 5],
      use_native_pdf: true,
    });
  });
});

describe('cardsApi', () => {
  it('approve(id) issues PATCH /cards/{id}/approve', async () => {
    mockInstance.patch.mockResolvedValueOnce({ data: { id: 4 } });

    await cardsApi.approve(4);

    expect(mockInstance.patch).toHaveBeenCalledWith('/cards/4/approve');
  });

  it('getForSession(id, status) appends status query param', async () => {
    mockInstance.get.mockResolvedValueOnce({ data: [] });

    await cardsApi.getForSession(11, 'pending');

    expect(mockInstance.get).toHaveBeenCalledWith('/cards/session/11?status=pending');
  });
});

describe('ragApi (R2)', () => {
  it('query() posts JSON body to /rag/query', async () => {
    mockInstance.post.mockResolvedValueOnce({
      data: { answer: 'x', citations: [] },
    });

    await ragApi.query({ query: 'What is attention?', paper_id: 42, top_k: 3 });

    expect(mockInstance.post).toHaveBeenCalledWith('/rag/query', {
      query: 'What is attention?',
      paper_id: 42,
      top_k: 3,
    });
  });

  it('query() omits optional fields when not provided', async () => {
    mockInstance.post.mockResolvedValueOnce({
      data: { answer: 'x', citations: [] },
    });

    await ragApi.query({ query: 'just a question' });

    expect(mockInstance.post).toHaveBeenCalledWith('/rag/query', {
      query: 'just a question',
    });
  });
});

describe('imagesApi (M7 encoding fix)', () => {
  // Cycle 1 Finding #14 (deferred from M6, fixed in M7) — `getImageUrl` and
  // `getOriginalImageUrl` must both encode the filename so reserved characters
  // (spaces, slashes, plus signs) survive the round trip to the backend.
  it('getImageUrl percent-encodes filenames containing spaces', () => {
    const url = imagesApi.getImageUrl(7, 'my photo.png');
    expect(url).toMatch(/\/images\/7\/my%20photo\.png$/);
  });

  it('getOriginalImageUrl percent-encodes filenames containing spaces', () => {
    const url = imagesApi.getOriginalImageUrl(7, 'my photo.png');
    expect(url).toMatch(/\/images\/7\/original\/my%20photo\.png$/);
  });
});
