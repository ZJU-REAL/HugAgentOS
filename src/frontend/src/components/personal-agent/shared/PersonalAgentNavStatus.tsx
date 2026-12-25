import { t } from '../../../i18n';
import { usePersonalUnread } from './notifications';
export function PersonalAgentNavStatus(){
  const unread=usePersonalUnread();
  if (unread<=0) return null;
  return <span className="jx-navCount" aria-label={t('{count} 条未读消息',{count:unread})}>{unread>99?'99+':unread}</span>;
}
