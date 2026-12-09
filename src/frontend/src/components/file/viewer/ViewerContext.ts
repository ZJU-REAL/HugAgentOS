import { createContext, useContext } from 'react';
import type { ArtifactLocation } from '../../../utils/artifactAccess';

/** What the surface around a viewer (canvas tab, preview dialog) offers to it. */
interface ViewerHost {
  /** Bottom toolbar; viewers put their own controls there through <DockSlot>. */
  dock: HTMLElement | null;
  file?: ArtifactLocation & { name: string };
  reload?: () => void;
  /** Too narrow for every control: viewers keep only what reading needs. */
  compact?: boolean;
}

export const ViewerContext = createContext<ViewerHost>({ dock: null });

export function useViewerHost() { return useContext(ViewerContext); }
