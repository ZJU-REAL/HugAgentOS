import { t } from '../../i18n';
import type { UserAgentItem } from '../../stores/agentStore';
import { formatDayLabel } from '../../utils/listTime';
import { LibraryDetail } from '../catalog/library';

/** 智能体的变更：每次改了什么，改之前和改之后。 */
export function AgentHistory({ agent, onBack }: { agent: UserAgentItem; onBack: () => void }) {
  const items = [...(agent.change_history || [])].reverse();
  return <LibraryDetail title={t('{name}的变更', { name: agent.name })} onBack={onBack}>
    {!items.length && <div className="jx-libMuted">{t('暂无变更记录')}</div>}
    {items.map((item, index) => <section key={`${item.timestamp}-${index}`} className="jx-agentChange">
      <header><strong>{item.content}</strong><span>{[[formatDayLabel(item.timestamp), item.operator_name].filter(Boolean).join(' '), item.version].filter(Boolean).join(t('，'))}</span></header>
      {item.details?.map((detail, row) => <div key={`${detail.field}-${row}`}>
        {item.details.length > 1 && <small>{detail.field}</small>}
        <del>{detail.before}</del><p>{detail.after}</p>
      </div>)}
    </section>)}
  </LibraryDetail>;
}
