import { useState } from 'react';
import { Button, Spin, type ButtonProps } from 'antd';
import { t, tCtx } from '../../i18n';
import { useAuthStore } from '../../stores';

/** 退出登录：在原地确认，不弹窗。 */
export function LogoutButton({ type }: Pick<ButtonProps, 'type'>) {
  const { doLogout, loggingOut } = useAuthStore();
  const [asking, setAsking] = useState(false);
  if (loggingOut) return <div className="jx-setInline" role="status"><Spin size="small" />{t('正在退出')}</div>;
  if (!asking) return <Button type={type} size="small" onClick={() => setAsking(true)}>{t('退出登录')}</Button>;
  return <div className="jx-setInline">
    <span>{t('退出登录？')}</span>
    <Button type="primary" danger size="small" onClick={() => void doLogout()}>{tCtx('leave', '退出')}</Button>
    <Button type="text" size="small" onClick={() => setAsking(false)}>{t('取消')}</Button>
  </div>;
}
