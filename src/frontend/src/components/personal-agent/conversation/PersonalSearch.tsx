import { useEffect, useRef, useState } from 'react';
import { Button, Input, Modal } from 'antd';
import { LoaderCircle, Search, X } from 'lucide-react';
import { Row, Section } from '../../ui';
import { personalApi, errorText, type PersonalSearchResult, type PersonalTask } from '../api';
import { taskTitle } from '../tasks/taskState';
import { when } from '../shared/when';
import { t } from '../../../i18n';

/** Typing pauses this long before a search starts. */
const PAUSE = 350;

interface PersonalSearchProps {
  open: boolean;
  mainChatId?: string;
  onClose: () => void;
  onOpenTask: (task: PersonalTask) => void;
  onSelectChat: (chatId?: string) => void;
}

/** Find where an IM message went: paste its link or message ID (or some of its text) and open its task or conversation. */
export function PersonalSearch({ open, mainChatId, onClose, onOpenTask, onSelectChat }: PersonalSearchProps) {
  const [query, setQuery] = useState('');
  const [result, setResult] = useState<PersonalSearchResult>();
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const text = query.trim();
  const now = useRef(false);
  useEffect(() => {
    setError('');
    if (!text) { setResult(undefined); setLoading(false); return; }
    const controller = new AbortController();
    const search = async () => {
      setLoading(true);
      try { setResult(await personalApi.search(text, controller.signal)); }
      catch (exc) { if (!controller.signal.aborted) setError(errorText(exc)); }
      finally { if (!controller.signal.aborted) setLoading(false); }
    };
    const timer = setTimeout(() => void search(), now.current ? 0 : PAUSE);
    now.current = false;
    return () => { clearTimeout(timer); controller.abort(); };
  }, [text, attempt]);
  const again = () => { now.current = true; setAttempt(value => value + 1); };
  const tasks = result?.tasks || [];
  const messages = result?.messages || [];
  return <Modal open={open} footer={null} closable={false} width={520} className="pa-search" onCancel={onClose} destroyOnHidden aria-label={t('查找消息或任务')}>
    <Input autoFocus variant="borderless" role="searchbox" prefix={<Search />} aria-label={t('消息内容、消息编号或链接')} placeholder={t('消息内容、消息编号或链接')}
      value={query} onChange={event => setQuery(event.target.value)} onPressEnter={again}
      suffix={loading ? <LoaderCircle className="pa-spin" aria-label={t('正在搜索')} /> : query ? <X role="button" aria-label={t('清空')} onClick={() => setQuery('')} /> : undefined} />
    {(error || result) && <div className="pa-search-body">
      {error ? <div className="pa-search-error" role="alert"><span>{error}</span><Button size="small" onClick={again}>{t('重试')}</Button></div>
        : !tasks.length && !messages.length && <p>{t('未找到结果，请尝试输入消息中的原文')}</p>}
      {!error && !!tasks.length && <Section title={t('任务')}>{tasks.map(task => <Row key={task.id} title={taskTitle(task).slice(0, 80)} onClick={() => { onOpenTask(task); onClose(); }}
        detail={task.status === 'failed' ? t('失败') : undefined} error={task.status === 'failed'} end={task.status === 'failed' ? undefined : when(task.updated_at)} />)}</Section>}
      {!error && !!messages.length && <Section title={t('消息')}>{messages.map(item => <Row key={item.message_id} title={item.preview || t('无文本')} end={when(item.at)}
        onClick={() => { onSelectChat(item.chat_id === mainChatId ? undefined : item.chat_id); onClose(); }} />)}</Section>}
    </div>}
  </Modal>;
}
