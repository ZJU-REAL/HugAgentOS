import { memo, useCallback, useMemo, useRef, useState, type ReactNode } from 'react';

import { callPluginDataSource } from '../api';
import { t } from '../i18n';
import { LoadError, SkeletonLines } from '../components/common/LoadState';
import { useUIStore } from '../stores';
import { resolveText } from './i18n';
import { resolveParams, unwrap } from './pointer';
import { getViewEntry } from './registry';
import type { ActionOutcome, ViewContext } from './ViewProps';
import type { ViewAction, ViewKind, ViewMap } from './types';

const PAGE_SIZE = 10;

// Stable identity for "no map declared" — a fresh `{}` per render would
// invalidate every child memo keyed on `map` (the tree canvas re-lays-out).
const EMPTY_MAP: ViewMap = {};

export interface PluginViewProps {
  slug: string;
  view: ViewKind;
  map?: ViewMap;
  actions?: ViewAction[];
  /** Raw tool output; `unwrap` keys are applied before mapping. */
  output: unknown;
  unwrapKeys?: string[];
  toolName?: string;
  options?: Record<string, string | number | boolean>;
  /** The contribution's resolved title, for views that render their own header. */
  viewTitle?: string;
  /** Called when the view parses a better title out of the payload (tab rename). */
  onTitle?: (title: string) => void;
  onOpenCanvas?: (canvasId: string) => void;
}

/** Views stay pure; the action lifecycle around them (proxy call, paging, filters, nested result) lives here. */
function PluginViewInner({
  slug,
  view,
  map,
  actions,
  output,
  unwrapKeys,
  toolName,
  options,
  viewTitle,
  onTitle,
}: PluginViewProps) {
  const setDetailModal = useUIStore((state) => state.setDetailModal);
  const [outcome, setOutcome] = useState<ActionOutcome | null>(null);
  const requestRef = useRef<AbortController | null>(null);

  const data = useMemo(() => unwrap(output, unwrapKeys), [output, unwrapKeys]);
  const entry = getViewEntry(view);

  const closeOutcome = useCallback(() => {
    requestRef.current?.abort();
    setOutcome(null);
  }, []);

  const runAction = useCallback<NonNullable<ViewContext['runAction']>>(
    (action, scopes, opts) => {
      const page = opts?.page ?? 1;
      const filters = opts?.filters ?? {};
      const paging = action.result?.paged
        ? {
            [action.result.page_param || 'page']: page,
            [action.result.page_size_param || 'page_size']: action.result.page_size || PAGE_SIZE,
          }
        : {};
      const params = {
        ...resolveParams(action.params, { root: data, node: scopes.node, item: scopes.item }),
        ...paging,
        ...filters,
      };

      requestRef.current?.abort();
      const controller = new AbortController();
      requestRef.current = controller;
      const request = { action, scopes, page, filters };
      setOutcome({ ...request, status: 'loading' });

      callPluginDataSource(slug, action.data_source, params, controller.signal)
        .then((result) => {
          if (controller.signal.aborted) return;
          setOutcome({ ...request, status: 'success', data: result });
        })
        .catch((error: unknown) => {
          if (controller.signal.aborted) return;
          setOutcome({ ...request, status: 'error', error: error instanceof Error ? error.message : String(error) });
        });
    },
    [data, slug],
  );

  const renderChild = useCallback<NonNullable<ViewContext['renderChild']>>(
    (spec, childData) => (
      <PluginView
        slug={slug}
        view={spec.view}
        map={spec.map}
        actions={spec.actions}
        output={childData}
        toolName={toolName}
        options={options}
      />
    ),
    [slug, toolName, options],
  );

  const ctx: ViewContext = useMemo(() => ({
    slug,
    toolName,
    root: data,
    options,
    viewTitle,
    setTitle: onTitle,
    openDetail: (title, body) => setDetailModal({ title, body }),
    runAction,
    closeOutcome,
    outcome,
    renderChild,
  }), [slug, toolName, data, options, viewTitle, onTitle, setDetailModal, runAction, closeOutcome, outcome, renderChild]);

  if (!entry) {
    return <div className="jx-pv-error">{t('该插件声明的展示类型不受支持：{view}', { view })}</div>;
  }

  const Component = entry.component;
  const body = <Component data={data} map={map || EMPTY_MAP} actions={actions} ctx={ctx} />;

  if (entry.handlesOutcome || !outcome) {
    return <div className={`jx-pv-root${entry.fills ? ' jx-pv-root--fill' : ''}`}>{body}</div>;
  }

  return (
    <div className="jx-pv-root">
      {body}
      <ActionOutcomePanel outcome={outcome} ctx={ctx} onClose={closeOutcome} />
    </div>
  );
}

/**
 * Memoized: the tool card re-renders on every stream tick, and an unchanged
 * plugin view (same output/map identity) must not re-run tree layout or charts.
 */
export const PluginView = memo(PluginViewInner);

function ActionOutcomePanel({
  outcome,
  ctx,
  onClose,
}: {
  outcome: ActionOutcome;
  ctx: ViewContext;
  onClose: () => void;
}): ReactNode {
  const { action } = outcome;

  return (
    <section className="jx-pv-outcome">
      <header className="jx-pv-outcomeHead">
        <span>{resolveText(action.label, action.id)}</span>
        <button type="button" onClick={onClose}>{t('关闭')}</button>
      </header>
      {outcome.status === 'loading' && <SkeletonLines rows={3} className="jx-pv-outcomeState" />}
      {outcome.status === 'error' && (
        <LoadError className="jx-pv-outcomeState" reason={outcome.error}
          onRetry={() => ctx.runAction?.(action, outcome.scopes, { page: outcome.page, filters: outcome.filters })} />
      )}
      {outcome.status === 'success' && action.result && ctx.renderChild && (
        <>
          {ctx.renderChild({ view: action.result.view, map: action.result.map }, outcome.data)}
          {action.result.paged && (
            <div className="jx-pv-pager">
              <button
                type="button"
                disabled={outcome.page <= 1}
                onClick={() => ctx.runAction?.(action, {}, { page: outcome.page - 1, filters: outcome.filters })}
              >
                {t('上一页')}
              </button>
              <span>{outcome.page}</span>
              <button
                type="button"
                onClick={() => ctx.runAction?.(action, {}, { page: outcome.page + 1, filters: outcome.filters })}
              >
                {t('下一页')}
              </button>
            </div>
          )}
        </>
      )}
    </section>
  );
}
