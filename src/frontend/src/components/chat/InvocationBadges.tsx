import { MessageOutlined } from '@ant-design/icons';

interface InvocationBadgesProps {
  mentionName?: string;
  skillName?: string;
  pluginName?: string;
  connectorName?: string;
  chatRefs?: { chat_id: string; title: string }[];
}

export function InvocationBadges({
  mentionName,
  skillName,
  pluginName,
  connectorName,
  chatRefs,
}: InvocationBadgesProps) {
  const badges = [
    ...[
      { key: 'mention', prefix: '@', name: mentionName, kind: 'mention' },
      { key: 'skill', prefix: '/', name: skillName, kind: 'skill' },
      { key: 'plugin', prefix: '/', name: pluginName, kind: 'plugin' },
      { key: 'connector', prefix: 'MCP', name: connectorName, kind: 'connector' },
    ].filter((item) => item.name),
    ...(chatRefs || []).map((chat) => ({
      key: `chat:${chat.chat_id}`, prefix: '', name: chat.title, kind: 'chat',
    })),
  ];

  if (badges.length === 0) return null;
  return (
    <div className="jx-msgChipBadges">
      {badges.map((item) => (
        <span key={item.key} className={`jx-msgChip jx-msgChip--${item.kind}`}>
          <span className="jx-msgChip-prefix">
            {item.kind === 'chat' ? <MessageOutlined /> : item.prefix}
          </span>{item.name}
        </span>
      ))}
    </div>
  );
}
