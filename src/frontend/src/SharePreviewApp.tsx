import { UserMarkdownBlock } from './components/chat/UserMarkdownBlock';
import { useEffect, useMemo, useState } from 'react';
import CitationMarkdownBlock from './components/citation/CitationMarkdownBlock';
import { PlanCard } from './components/chat/PlanCard';
import { SharedFiles } from './components/share/SharedFiles';
import { renderSharedToolRecord } from './components/share/SharedToolRecord';
import type { ShareMessageItem, SharePayload } from './components/share/shareTypes';
import { Button } from 'antd';
import { Printer } from 'lucide-react';
import { ListSkeleton } from './components/ui';
import { formatDateKey } from './utils/date';
import { usePageConfig, usePageConfigPolling } from './hooks/usePageConfig';
import { t } from './i18n';
import { API_BASE } from './utils/apiBase';

function ShareItemBody({ item }: { item: ShareMessageItem }) {
  if (item.role === 'user') return item.content ? <UserMarkdownBlock text={item.content} /> : null;
  const renderText = (text: string, key?: string) => (
    <CitationMarkdownBlock key={key} text={text} isMarkdown={Boolean(item.is_markdown)} citations={[]} />
  );
  if (!item.tool_record) return item.content ? renderText(item.content) : null;
  const { nodes, textIncluded } = renderSharedToolRecord(item.tool_record, renderText);
  return (
    <>
      {nodes}
      {!textIncluded && item.content && renderText(item.content, 'content')}
    </>
  );
}

export default function SharePreviewApp() {
  usePageConfigPolling();
  const brandName = usePageConfig('branding.product_name', 'HugAgentOS');
  const logo = usePageConfig('branding.logo_url', '/home/logo.svg');

  const shareId = useMemo(() => new URLSearchParams(window.location.search).get('share') || '', []);
  const [loading, setLoading] = useState(true);
  const [expired, setExpired] = useState(false);
  const [payload, setPayload] = useState<SharePayload | null>(null);
  const visibleShareTitle = useMemo(() => {
    const rawTitle = payload?.title?.trim();
    return rawTitle || t('未命名分享');
  }, [payload?.title]);
  const sharePageTitle = useMemo(() => {
    return `${brandName}${t('会话分享：')}${visibleShareTitle}`;
  }, [brandName, visibleShareTitle]);

  useEffect(() => {
    if (typeof document === 'undefined') return;
    if (loading) {
      document.title = `${brandName}${t('会话分享')}`;
      return;
    }
    if (expired || !payload) {
      document.title = `${brandName}${t('会话分享：链接已失效')}`;
      return;
    }
    document.title = sharePageTitle;
  }, [loading, expired, payload, sharePageTitle, brandName]);

  useEffect(() => {
    if (!shareId) {
      setExpired(true);
      setLoading(false);
      return;
    }

    let active = true;
    const load = async () => {
      try {
        const response = await fetch(`${API_BASE}/v1/chat-shares/${shareId}`);
        if (!response.ok) {
          if (active) {
            setExpired(true);
            setLoading(false);
          }
          return;
        }
        const result = await response.json();
        if (!active) return;
        setPayload(result?.data || null);
      } catch {
        if (active) setExpired(true);
      } finally {
        if (active) setLoading(false);
      }
    };

    void load();
    return () => {
      active = false;
    };
  }, [shareId]);

  if (loading) return <div className="jx-sharedChat" aria-busy="true"><main><ListSkeleton /></main></div>;
  if (expired || !payload) return <div className="jx-sharedChat is-expired"><main>
    <img src={logo} alt="" />
    <h1>{t('链接已失效')}</h1>
    <p>{t('请联系分享者重新获取')}</p>
  </main></div>;

  const byline = [t('{name} {date} 分享', { name: payload.created_by_username || t('用户'), date: formatDateKey(payload.created_at).slice(5) }),
    payload.expires_at && t('{date} 到期', { date: formatDateKey(payload.expires_at).slice(5) })].filter(Boolean).join(t('，'));
  return <div className="jx-sharedChat">
    <header>
      <img src={logo} alt="" />
      <h1 title={visibleShareTitle}>{visibleShareTitle}</h1>
      <span>{byline}</span>
      <Button icon={<Printer />} onClick={() => window.print()}>{t('打印')}</Button>
    </header>
    <main>{(payload.items || []).map((item, index) => {
      const user = item.role === 'user' ? ' user' : '';
      return <section key={`${item.created_at || index}-${index}`} className={`jx-msg ${item.role}`}><div className={`jx-msgInner${user}`}><div className="jx-msgContent">
        {item.plan_data && <PlanCard {...item.plan_data} />}
        <div className={`jx-bubble${user} jx-md`}><div className="jx-msgText"><ShareItemBody item={item} /></div></div>
        {!!item.files?.length && <SharedFiles shareId={payload.share_id} files={item.files} />}
      </div></div></section>;
    })}</main>
    <footer>{t('内容由 AI 生成，请注意甄别')}</footer>
  </div>;
}
