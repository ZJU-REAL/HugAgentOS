import { Button } from 'antd';
import { PackageOpen } from 'lucide-react';
import { t } from '../../i18n';
import { Blank } from '../ui';

interface LibraryEmptyProps { query: string; title: string; onMarket?: () => void; onCreate?: () => void; createText?: string }

/** 清单为空：没有内容时给出获取的办法，搜不到时可以自己建一个。 */
export function LibraryEmpty({ query, title, onMarket, onCreate, createText = t('手动创建') }: LibraryEmptyProps) {
  if (query.trim()) return <div className="jx-libNone">{t('未找到“{name}”', { name: query.trim() })}{onCreate && <Button size="small" onClick={onCreate}>{createText}</Button>}</div>;
  return <Blank icon={<PackageOpen />} title={title} action={(onMarket || onCreate) && <>
    {onMarket && <Button type="primary" onClick={onMarket}>{t('前往市场')}</Button>}
    {onCreate && <Button onClick={onCreate}>{createText}</Button>}
  </>} />;
}
