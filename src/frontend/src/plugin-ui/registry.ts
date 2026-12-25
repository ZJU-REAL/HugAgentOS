import type { ComponentType } from 'react';

import type { ViewProps } from './ViewProps';
import type { ViewKind } from './types';

import { BadgeView, KVView, ListView, MarkdownView, MetricsView, SectionsView, TableView } from './views/document';
import { ComparisonView, DistributionView, RankingView, ScoreView, TimelineView, TimeseriesView } from './views/analytic';
import { GalleryView, LinkCardView, StatusListView, TabsView, TraceView, TreeGraphView } from './views/container';

export interface ViewEntry {
  component: ComponentType<ViewProps>;
  /** The view places an action's result itself; otherwise the host renders it beneath the view. */
  handlesOutcome?: boolean;
  /** Views that want the full height of a canvas rather than card flow. */
  fills?: boolean;
}

const VIEW_REGISTRY: Record<ViewKind, ViewEntry> = {
  badge: { component: BadgeView },
  kv: { component: KVView },
  list: { component: ListView },
  table: { component: TableView },
  markdown: { component: MarkdownView },
  sections: { component: SectionsView },
  metrics: { component: MetricsView },

  timeseries: { component: TimeseriesView },
  ranking: { component: RankingView },
  comparison: { component: ComparisonView },
  distribution: { component: DistributionView },
  score: { component: ScoreView },
  timeline: { component: TimelineView },

  'tree-graph': { component: TreeGraphView, handlesOutcome: true, fills: true },
  gallery: { component: GalleryView },
  'status-list': { component: StatusListView },
  trace: { component: TraceView },
  'link-card': { component: LinkCardView },
  tabs: { component: TabsView },
};

export function getViewEntry(kind: string): ViewEntry | null {
  return kind in VIEW_REGISTRY ? VIEW_REGISTRY[kind as ViewKind] : null;
}
