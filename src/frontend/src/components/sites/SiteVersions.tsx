import { useEffect, useState } from 'react';
import { Button, message } from 'antd';
import { useResetOnChange } from '../../hooks/useResetOnChange';
import { getSiteDetail, rollbackSite, type SiteItem, type SiteVersionItem } from '../../api';
import { t } from '../../i18n';
import { formatListTime } from '../../utils/listTime';
import { LoadError } from '../common/LoadState';
import { List, Row, confirmAction } from '../ui';
import { formatSize } from './siteFormatting';

export function SiteVersions({ site, onChanged }: { site: SiteItem; onChanged: (site: SiteItem) => void }) {
  const [versions, setVersions] = useState<SiteVersionItem[]>([]);
  const [error, setError] = useState('');
  const [attempt, setAttempt] = useState(0);
  useResetOnChange([site.site_id, site.origin, site.current_version, attempt], () => setError(''));
  useEffect(() => {
    let live = true;
    getSiteDetail(site.site_id, site.origin)
      .then(detail => { if (live) setVersions([...detail.versions].reverse()); })
      .catch((failure: Error) => { if (live) setError(failure.message); });
    return () => { live = false; };
  }, [site.site_id, site.origin, site.current_version, attempt]);

  const rollback = (version: number) => confirmAction({
    title: t('回滚到 v{n}？', { n: version }), content: t('线上内容将立即切换到 v{n}。', { n: version }), okText: t('回滚', { n: version }), onOk: async () => {
      try { onChanged(await rollbackSite(site.site_id, version, site.origin)); }
      catch (failure) { message.error(t('回滚失败：') + (failure as Error).message); throw failure; }
    },
  });
  if (error) return <LoadError title={t('版本加载失败')} reason={error} onRetry={() => setAttempt(attempt + 1)} />;
  return <List cols className="jx-sites-versions">{versions.map(item => <Row key={item.version} title={`v${item.version}`}
    detail={`${formatListTime(item.created_at)}\u3000${t('{n} 个文件', { n: item.file_count })}，${formatSize(item.total_size_bytes)}`}
    end={item.version === site.current_version ? t('当前版本') : undefined}
    actions={item.version === site.current_version ? undefined : <Button size="small" onClick={() => rollback(item.version)}>{t('回滚到此版本')}</Button>} />)}</List>;
}
