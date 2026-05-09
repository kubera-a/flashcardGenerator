import { describe, expect, it } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { renderWithImages } from '../renderWithImages';

// Cycle 1 Finding #7 — `renderWithImages` is the one place M7 changed image
// URL semantics (percent-encoding + onError fallback). It had zero tests.
// These pin: text-only passthrough, single-marker substitution, multi-marker
// iteration, and the onError stored-URL fallback (which the implementer's
// note explicitly flagged as a sanity-check item).

describe('renderWithImages', () => {
  it('returns plain text unchanged when no markers are present', () => {
    render(<div data-testid="root">{renderWithImages('just words', 1)}</div>);
    expect(screen.getByTestId('root')).toHaveTextContent('just words');
    expect(screen.queryByRole('img')).not.toBeInTheDocument();
  });

  it('replaces a [IMAGE: name] marker with an <img> using the original-image URL', () => {
    render(<div>{renderWithImages('see [IMAGE: cat.png] now', 7)}</div>);
    const img = screen.getByRole('img', { name: 'cat.png' });
    expect(img).toBeInTheDocument();
    expect(img.getAttribute('src')).toMatch(/\/images\/7\/original\/cat\.png$/);
  });

  it('handles multiple markers in one string and renders one <img> per marker', () => {
    render(<div>{renderWithImages('[IMAGE: a.png] middle [IMAGE: b.png]', 1)}</div>);
    const imgs = screen.getAllByRole('img');
    expect(imgs).toHaveLength(2);
    expect(imgs[0].getAttribute('alt')).toBe('a.png');
    expect(imgs[1].getAttribute('alt')).toBe('b.png');
    // Surrounding text is preserved between markers.
    expect(screen.getByText(/middle/)).toBeInTheDocument();
  });

  it('falls back to the stored-filename URL when the original image errors', () => {
    render(<div>{renderWithImages('[IMAGE: my photo.png]', 3)}</div>);
    const img = screen.getByRole('img', { name: 'my photo.png' });

    // First load fails — the onError handler should swap src to the stored
    // URL constructed from `${sessionId}_${filename.replace(/ /g, '_')}`.
    fireEvent.error(img);
    expect(img.getAttribute('src')).toMatch(/\/images\/3\/3_my_photo\.png$/);
  });

  it('preserves text segments before, between, and after markers', () => {
    render(
      <div data-testid="root">
        {renderWithImages('start [IMAGE: x.png] end', 1)}
      </div>,
    );
    expect(screen.getByTestId('root')).toHaveTextContent('start');
    expect(screen.getByTestId('root')).toHaveTextContent('end');
  });
});
