import { ArrowRight, Square } from 'lucide-react';
import { t } from '../../i18n';

export function ComposerSendButton({ stopping, disabled, onSend, onStop }: {
  stopping: boolean;
  disabled: boolean;
  onSend: () => void;
  onStop?: () => void;
}) {
  return <button type="button" className="jx-sendBtn" disabled={!stopping && disabled}
    aria-label={stopping ? t('中止') : t('发送')} onClick={() => stopping ? onStop?.() : onSend()}>
    {stopping ? <Square /> : <ArrowRight />}
  </button>;
}
