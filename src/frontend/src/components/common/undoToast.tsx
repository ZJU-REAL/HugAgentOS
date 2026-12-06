import { Button, message } from 'antd';
import { t } from '../../i18n';

/** 做完再给一次反悔的机会，代替事前的确认框。 */
export function undoToast(text: string, undo: () => void) {
  const key = `undo-${Date.now()}`;
  void message.open({ key, duration: 6, content: <>{text}<Button type="link" size="small" onClick={() => { message.destroy(key); undo(); }}>{t('撤销')}</Button></> });
}
