import { Button } from 'antd';
import { getMcpMarketItem } from '../../api';
import { t } from '../../i18n';
import type { McpMarketItem } from '../../types';
import { formatDayLabel } from '../../utils/listTime';
import { DetailError, LibraryDetail, LibraryFacts, LibrarySection, ToolList, useMarketDetail } from './library';
import { McpIcon } from './McpIcon';
import { McpInstallCard } from './McpInstallCard';
import { systemProvided } from './mcpSetup';

interface DetailProps {
  item: McpMarketItem; busy: boolean; asking: boolean; installable: boolean; canInstall: boolean; open?: () => void;
  onStart: () => void; onDone: (result: { server_id?: string; action?: string }) => void; onCancel: () => void;
}

export function McpMarketDetail({ item, busy, asking, installable, canInstall, open, onStart, onDone, onCancel }: DetailProps) {
  const { data, error, reload } = useMarketDetail(item.slug, getMcpMarketItem);
  const tools = data?.tools ?? [];
  return <LibraryDetail icon={<McpIcon id={item.slug} icon={item.icon} name={item.display_name} size={24} />} title={item.display_name} actions={<>
    {open && <Button size="small" onClick={open}>{t('打开')}</Button>}
    {installable && !asking && <Button type={item.installed ? 'default' : 'primary'} size="small" loading={busy} onClick={onStart}>
      {!item.installed ? t('安装') : item.credentials_managed_by_admin ? t('重新安装') : t('更新凭据')}
    </Button>}
  </>}>
    {asking && <McpInstallCard item={item} onDone={onDone} onCancel={onCancel} />}
    {!canInstall && !item.installed && !systemProvided(item) && <div>{t('要管理员给你开通才能装')}</div>}
    {item.status !== 'active' && <div>{item.status_reason || t('服务有变化，管理员确认后才能装')}</div>}
    <DetailError reason={error} onRetry={() => void reload()} />
    <div>{item.description}</div>
    {tools.length > 0 && <LibrarySection title={t('可以做什么')}><ToolList tools={tools} /></LibrarySection>}
    <LibraryFacts items={[
      { label: t('工具'), value: item.listing_notice.discovery_mode === 'per_install' ? t('安装后按你的账号读取') : undefined },
      { label: t('需要'), value: item.credentials_managed_by_admin ? undefined : item.auth_schema?.map(field => field.label || field.key).join(t('、')) },
      { label: t('凭据'), value: item.credentials_managed_by_admin ? t('管理员已配置') : undefined },
      { label: t('分类'), value: t(item.category) },
      { label: t('作者'), value: item.publisher_name },
      { label: t('连接方式'), value: item.transport === 'streamable_http' ? 'Streamable HTTP' : item.transport === 'sse' ? 'SSE' : undefined },
      { label: t('验证'), value: item.last_verified_at ? t('{time} 通过', { time: formatDayLabel(item.last_verified_at) }) : undefined },
      { label: t('版本'), value: item.version },
    ]} />
  </LibraryDetail>;
}
