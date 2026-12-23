import React from 'react';
import { authFetch } from '../../../api';
import { citeTag, preview } from './utils';
import { t } from '../../../i18n';
import { KBAssetThumbs } from '../../kb/KBAssetThumbs';
import { extractAssetRefs, type KBAssetRef } from '../../kb/kbAssets';
import { API_BASE } from '../../../utils/apiBase';
import { PREVIEW_LEN } from '../../../constants/tools';

export type SetDetailModal = (modal: { title: string; body: React.ReactNode } | null) => void;
type HitItem = Record<string, unknown>;

function renderKbHits(out: unknown, setDetailModal: SetDetailModal, mode: 'dataset' | 'local'): React.ReactNode {
  const data = (out && typeof out === 'object' ? out : {}) as Record<string, unknown>;
  const rawItems = Array.isArray(data.items) ? data.items : (mode === 'local' && Array.isArray(out) ? out : []);
  const items = rawItems.filter((x): x is HitItem => !!x && typeof x === 'object');
  if (!items.length) return <div className="jx-tr-empty">{t('未检索到相关内容')}</div>;
  return (
    <div className="jx-tr-kbList">
      {items.map((item, idx) => {
        const docName = String((mode === 'dataset' ? (item['文件名称'] || item.title || item.document_name) : item.title) || t('未知文档'));
        const content = String((mode === 'dataset' ? (item['文件内容'] || item.content) : item.content) || '');
        const score = mode === 'local' && typeof item.score === 'number' ? t('相关度 {n}%', { n: (item.score * 100).toFixed(1) }) : '';
        const assets: KBAssetRef[] = mode === 'local'
          ? (Array.isArray(item.images) && item.images.length ? (item.images as KBAssetRef[]) : extractAssetRefs(content))
          : [];
        const openDetail = async () => {
          const dsId = typeof item.dataset_id === 'string' ? item.dataset_id : '';
          const docId = typeof item.document_id === 'string' ? item.document_id : '';
          if (mode === 'dataset' && dsId && docId) {
            setDetailModal({ title: docName, body: <div className="jx-tr-detailBody" style={{ color: 'var(--color-text-tertiary)' }}>{t('正在加载全文…')}</div> });
            try {
              const json = await (await authFetch(`${API_BASE}/v1/catalog/kb/${dsId}/documents/${docId}`)).json() as Record<string, unknown>;
              const detail = (json?.data ?? json) as Record<string, unknown>;
              setDetailModal({ title: String(detail?.title || docName), body: <div className="jx-tr-detailBody">{String(detail?.content || content || t('暂无内容'))}</div> });
              return;
            } catch { /* fallback to inline content */ }
          }
          setDetailModal({ title: docName, body: <div className="jx-tr-detailBody">{content || t('暂无内容')}{assets.length > 0 && <KBAssetThumbs assets={assets} />}</div> });
        };
        return (
          <div key={idx} className="jx-tr-kbItem jx-tr-kbItem--clickable" onClick={() => void openDetail()} title={t('点击查看全文')}>
            <div className="jx-tr-kbDocName"><span className="jx-tr-kbIdx">{idx + 1}</span>{docName}{citeTag(item)}{score && <span className="jx-tr-kbScore">{score}</span>}</div>
            {content && <div className="jx-tr-kbPreview"><div className="jx-tr-kbContent">{preview(content)}</div>{content.length > PREVIEW_LEN && <span className="jx-tr-kbMore">{t('查看全文 →')}</span>}</div>}
            {assets.length > 0 && <KBAssetThumbs assets={assets} />}
          </div>
        );
      })}
    </div>
  );
}

export const renderRetrieveDatasetContent = (out: unknown, setDetailModal: SetDetailModal): React.ReactNode => renderKbHits(out, setDetailModal, 'dataset');
export const renderRetrieveLocalKB = (out: unknown, setDetailModal: SetDetailModal): React.ReactNode => renderKbHits(out, setDetailModal, 'local');
