import { Button, Spin } from 'antd';
import { t } from '../../i18n';
import { AskCard } from '../ui';

const STEPS = ['starting', 'waiting_for_user', 'processing_callback', 'installing'] as const;

interface OAuthProgressCardProps { stage: string; url?: string; /** 最后一步在做什么，例如「保存连接器」 */ lastStep: string; cancelText: string; onCancel: () => void }

/** 网页授权进行到哪一步。授权页在新标签里，关掉了可以重新打开。 */
export function OAuthProgressCard({ stage, url, lastStep, cancelText, onCancel }: OAuthProgressCardProps) {
  const current = Math.max(0, STEPS.indexOf(stage as typeof STEPS[number]));
  const steps = [t('打开登录页'), t('等待登录'), t('确认授权'), lastStep];
  return <AskCard title={t('在新标签页登录并同意')} actions={<>
    {url && <Button size="small" href={url} target="_blank" rel="noreferrer">{t('重新打开')}</Button>}
    <Button type="text" size="small" onClick={onCancel}>{cancelText}</Button>
  </>}>
    <ol className="jx-libSteps" role="status">{steps.map((step, index) => <li key={step} className={index === current ? 'is-on' : undefined}>{index === current && <Spin size="small" />}{step}</li>)}</ol>
  </AskCard>;
}
