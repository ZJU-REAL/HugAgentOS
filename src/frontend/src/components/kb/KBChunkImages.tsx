import { useMemo } from 'react';
import { KBAssetThumbs } from './KBAssetThumbs';
import { extractAssetRefs } from './kbAssets';

/** Figures of a chunk. Its body renders as plain text, where the asset links are only literal markdown. */
export function KBChunkImages({ content }: { content: string }) {
  const assets = useMemo(() => extractAssetRefs(content), [content]);
  return <KBAssetThumbs assets={assets} />;
}
