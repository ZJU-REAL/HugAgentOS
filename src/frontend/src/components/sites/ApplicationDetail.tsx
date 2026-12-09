import { useState } from 'react';
import { Button } from 'antd';
import { t } from '../../i18n';
import { ApplicationDataPanel } from './ApplicationDataPanel';
import { isMcpApplication, type Application } from './applicationApi';
import { startMcpEdit } from './hostedResourceEditor';
import { MCPManagementPanel } from './MCPManagementPanel';
import { ResourceHeader } from './ResourceHeader';

/** A hosted MCP service, or a database whose site is gone. */
export function ApplicationDetail({ app, onBack, onChanged }: { app: Application; onBack?: () => void; onChanged: () => void }) {
  const isMcp = isMcpApplication(app);
  const [tab, setTab] = useState(isMcp ? 'mcp' : 'data');
  const [opening, setOpening] = useState(false);
  const edit = () => { setOpening(true); void startMcpEdit(app).finally(() => setOpening(false)); };
  return <ResourceHeader title={app.title} onBack={onBack} tab={tab} onTab={setTab}
    detail={isMcp ? `${app.mcp_enabled ? t('已发布') : t('未发布')}，${t('{n} 个工具', { n: app.tools.length })}` : t('{n} 个数据表', { n: Object.keys(app.tables).length })}
    actions={isMcp && <Button loading={opening} onClick={edit}>{t('编辑')}</Button>}
    tabs={[
      { key: 'mcp', label: 'MCP', children: <MCPManagementPanel app={app} target="cloud" onChanged={onChanged} /> },
      { key: 'data', label: t('数据'), children: <ApplicationDataPanel applicationId={app.id} onChanged={onChanged} /> },
    ]} />;
}
