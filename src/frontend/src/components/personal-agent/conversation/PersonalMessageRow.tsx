import { useRef } from 'react';
import { message } from 'antd';
import { Copy, FileText } from 'lucide-react';
import { CitationMarkdownBlock } from '../../citation';
import { CollapsibleUserText } from '../../chat/CollapsibleUserText';
import { copyHtmlToClipboard } from '../../../utils/clipboard';
import { DeliveredFiles } from '../../chat/DeliveredFiles';
import { IconButton } from '../../ui';
import { CHANNELS } from '../../../constants/channels';
import { type PersonalMessage } from '../api';
import { t } from '../../../i18n';

const NO_CITATIONS: never[] = [];

/** Where a message came from, when it is not simply the two of you talking here. */
function origin(row: PersonalMessage): string {
  if (row.role === 'user') {
    const channel = CHANNELS.find(item => item.type === row.channel_type);
    return channel ? t(channel.label) : '';
  }
  if (row.heartbeat) return t('主动提醒');
  // A schedule's own instruction is not shown; its result says which schedule it came from.
  return row.schedule_title != null ? row.schedule_title || t('定时任务') : '';
}

interface Props {
  row: PersonalMessage;
  /** Sent from this page and not yet stored: no actions until it is. */
  pending?: boolean;
}

/** One message, in the same look as the HugAgentOS chat. */
export function PersonalMessageRow({ row, pending }: Props) {
  const body = useRef<HTMLDivElement>(null);
  async function copy() {
    // The rendered HTML keeps tables and lists in Word; the source is the plain text.
    const html = body.current?.innerHTML || '';
    if (await copyHtmlToClipboard(html, row.content)) message.success(t('已复制'));
    else message.error(t('复制失败，请手动复制'));
  }
  const user = row.role === 'user';
  const from = origin(row);
  return <article className={'pa-message jx-revealHost pa-message-' + row.role + (pending ? ' pa-message-pending' : '')} aria-busy={pending || undefined} data-message-id={row.id} data-delivery={row.artifacts?.length ? true : undefined} data-task-id={row.work_item_id} data-task-ids={row.work_item_ids?.join(',')}>
    {from && <div className="pa-message-origin">{from}</div>}
    <div className={'jx-msg ' + row.role}>
      <div className={'jx-msgInner' + (user ? ' user' : '')}><div className="jx-msgContent">
        <div className={'jx-bubble jx-md' + (user ? ' user' : '')}>
          {/* A long user message folds; its toggle stays outside the copied text. */}
          {user ? <CollapsibleUserText contentRef={body} className="jx-msgText pa-message-text" text={row.content} /> : <div ref={body} className="jx-msgText pa-message-text">
            <CitationMarkdownBlock text={row.content} isMarkdown citations={NO_CITATIONS} />
          </div>}
        </div>
        {!!row.artifacts?.length && <DeliveredFiles artifacts={row.artifacts} />}
        {row.attachments?.length && !row.artifacts?.length ? <div className="pa-message-files">{row.attachments.map(file => <a key={file.id} href={file.url} target="_blank" rel="noopener noreferrer"><FileText />{file.name}</a>)}</div> : null}
        {!pending && <div className="pa-message-actions jx-reveal">{/* layout-ok: one icon button */}<IconButton label={t('复制')} icon={<Copy />} onClick={() => void copy()} /></div>}
      </div></div>
    </div>
  </article>;
}
