import { Button, Modal } from 'antd';
import { useAuthStore } from '../../stores';
import { t } from '../../i18n';

export default function AuthExpiredModal() {
  const url = useAuthStore(s => s.authExpiredUrl);
  return <Modal title={t('登录已过期')} open={!!url} width={340} centered closable={false} mask={{ closable: false }} keyboard={false}
    footer={<Button type="primary" onClick={() => { window.location.href = url!; }}>{t('重新登录')}</Button>}>
    {t('未发送的内容已保留。')}
  </Modal>;
}
