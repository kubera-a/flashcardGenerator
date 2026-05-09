import type { ReactNode } from 'react';
import { imagesApi } from '../../api/client';

// Convert [IMAGE: filename] references in card text into <img> tags. Falls back
// to the stored-filename URL if the original lookup 404s — covers cards
// generated before the image-store rename.
export function renderWithImages(text: string, sessionId: number): ReactNode {
  const pattern = /\[IMAGE:\s*([^\]]+)\]/g;
  const parts: ReactNode[] = [];
  let lastIndex = 0;
  let match;
  let key = 0;

  while ((match = pattern.exec(text)) !== null) {
    if (match.index > lastIndex) {
      parts.push(text.substring(lastIndex, match.index));
    }

    const filename = match[1].trim();
    const imageUrl = imagesApi.getOriginalImageUrl(sessionId, filename);
    parts.push(
      <img
        key={key++}
        src={imageUrl}
        alt={filename}
        className="card-image"
        style={{ maxWidth: '100%', maxHeight: '400px', objectFit: 'contain', display: 'block', margin: '8px auto' }}
        onError={(e) => {
          const target = e.target as HTMLImageElement;
          const storedUrl = imagesApi.getImageUrl(sessionId, `${sessionId}_${filename.replace(/ /g, '_')}`);
          if (target.src !== storedUrl) {
            target.src = storedUrl;
          }
        }}
      />,
    );

    lastIndex = match.index + match[0].length;
  }

  if (lastIndex < text.length) {
    parts.push(text.substring(lastIndex));
  }

  return <>{parts}</>;
}
