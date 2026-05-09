import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { sessionsApi, cardsApi } from '../client';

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

vi.mock('axios', () => ({
  default: {
    create: vi.fn(() => mockInstance),
  },
}));

describe('sessionsApi', () => {
  beforeEach(() => {
    mockInstance.get.mockReset();
    mockInstance.post.mockReset();
    mockInstance.patch.mockReset();
    mockInstance.delete.mockReset();
  });

  afterEach(() => {
    vi.clearAllMocks();
  });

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
  beforeEach(() => {
    mockInstance.get.mockReset();
    mockInstance.patch.mockReset();
    mockInstance.post.mockReset();
  });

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
