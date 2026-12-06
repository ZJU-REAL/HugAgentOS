import { useRef, type ReactNode } from 'react';
import { Button, Input } from 'antd';
import { FileText, LoaderCircle, Plus, X } from 'lucide-react';
import { ComposerSendButton } from '../../chat/ComposerSendButton';
import { IconButton } from '../../ui';
import { t } from '../../../i18n';

export interface ComposerFile { file_id: string; name: string }

interface PersonalComposerProps {
  label: string;
  placeholder: string;
  value: string;
  onChange: (text: string) => void;
  onSend: () => void;
  onStop?: () => void;
  sending?: boolean;
  files?: ComposerFile[];
  uploading?: boolean;
  onAttach?: (files: FileList) => void;
  onRemoveFile?: (id: string) => void;
  error?: string;
  onRetry?: () => void;
  /** One line above the text: where the reply goes, or a question put away. */
  context?: ReactNode;
  /** Beside the send button. */
  tools?: ReactNode;
}

/** The composer of the agent's conversations: what it needs to say about itself goes on one line above the text. */
export function PersonalComposer({ label, placeholder, value, onChange, onSend, onStop, sending, files = [], uploading, onAttach, onRemoveFile, error, onRetry, context, tools }: PersonalComposerProps) {
  const input = useRef<HTMLInputElement>(null);
  const empty = !value.trim() && !files.length;
  return <div className="pa-composer" aria-busy={sending}>
    {error && <div className="pa-composer-context" role="alert"><span className="pa-error">{error}</span>{onRetry && <Button size="small" onClick={onRetry}>{t('重试')}</Button>}</div>}
    {context && <div className="pa-composer-context">{context}</div>}
    {(files.length > 0 || uploading) && <div className="pa-composer-context">
      {uploading && <span><LoaderCircle className="pa-spin" />{t('正在上传')}</span>}
      {files.map(file => <span key={file.file_id}><FileText /><b>{file.name}</b>
        <button type="button" className="pa-bare" aria-label={t('移除 {name}', { name: file.name })} onClick={() => onRemoveFile?.(file.file_id)}><X /></button></span>)}
    </div>}
    <div className="pa-composer-box">
      <Input.TextArea variant="borderless" aria-label={label} placeholder={placeholder} value={sending ? '' : value} disabled={sending} autoSize={{ minRows: 1, maxRows: 7 }}
        onChange={event => onChange(event.target.value)}
        onKeyDown={event => { if (event.key === 'Enter' && !event.shiftKey) { event.preventDefault(); onSend(); } }} />
      <div className="pa-composer-tools">
        {onAttach && <>
          <input type="file" multiple hidden ref={input} aria-label={t('添加附件')} onChange={event => { if (event.target.files?.length) onAttach(event.target.files); event.target.value = ''; }} />
          <IconButton label={t('添加附件')} icon={<Plus />} disabled={sending || uploading} onClick={() => input.current?.click()} />
        </>}
        <span className="pa-grow" />
        {tools}
        {sending ? <Button className="pa-sending" shape="circle" aria-label={t('正在发送')} icon={<LoaderCircle className="pa-spin" />} disabled />
          : <ComposerSendButton stopping={!!onStop && empty} disabled={empty || !!uploading} onSend={onSend} onStop={onStop} />}
      </div>
    </div>
  </div>;
}
