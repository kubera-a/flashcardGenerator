import { describe, expect, it } from 'vitest';
import { getErrorMessage } from '../errors';

// CRITIQUE-r4 #4 — pin the per-page fallback semantics. Before the
// fix, axios errors with no parseable `response.data.detail` surfaced
// "Request failed with status code 502" / "Network Error" instead of
// the caller's fallback string. The helper now distinguishes axios
// transport errors from arbitrary Error-typed throws.

describe('getErrorMessage', () => {
  it('returns FastAPI detail when present', () => {
    const err = {
      isAxiosError: true,
      response: { data: { detail: 'top_k must be between 1 and 20' } },
    };
    expect(getErrorMessage(err, 'fallback')).toBe(
      'top_k must be between 1 and 20',
    );
  });

  it('returns the caller-provided fallback for axios errors without a detail (e.g., 502 with HTML body)', () => {
    // Mimics axios's shape for a network-layer failure: `isAxiosError`
    // is true, no `response.data.detail`, and `message` is the
    // user-hostile "Request failed with status code 502".
    const err = Object.assign(new Error('Request failed with status code 502'), {
      isAxiosError: true,
    });
    expect(getErrorMessage(err, 'Failed to find related papers. Please try again.')).toBe(
      'Failed to find related papers. Please try again.',
    );
  });

  it('returns the caller-provided fallback for an axios "Network Error"', () => {
    const err = Object.assign(new Error('Network Error'), {
      isAxiosError: true,
    });
    expect(getErrorMessage(err, 'fallback copy')).toBe('fallback copy');
  });

  it('returns Error.message for non-axios Error instances (domain errors thrown by user code)', () => {
    const err = new Error('custom domain error');
    expect(getErrorMessage(err, 'fallback')).toBe('custom domain error');
  });

  it('returns the default fallback when input has no usable shape', () => {
    expect(getErrorMessage({}, 'page fallback')).toBe('page fallback');
    expect(getErrorMessage(null, 'page fallback')).toBe('page fallback');
    expect(getErrorMessage(undefined, 'page fallback')).toBe('page fallback');
  });

  it('uses the documented default fallback when no fallback is provided', () => {
    expect(getErrorMessage({})).toMatch(/something went wrong/i);
  });
});
