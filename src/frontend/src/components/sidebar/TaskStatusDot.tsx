import { Tooltip } from 'antd';
import { CircleAlert } from 'lucide-react';
import { t } from '../../i18n';
import type { TaskStatus } from '../../stores/taskNotificationStore';
import '../../styles/task-status.css';

const LABELS: Record<Exclude<TaskStatus, 'idle'>, string> = {
  running: t('运行中'), waiting: t('等待输入或确认'), failed: t('任务失败'), completed: t('任务已完成，结果未读'),
};

/** Blue dot: something waits for the user. Grey icons: running or failed. Read results show nothing. */
export function TaskStatusDot({ status, seen = false }: { status: TaskStatus; seen?: boolean }) {
  if (status === 'idle' || seen) return null;
  return <Tooltip title={LABELS[status]}>
    <span className={`jx-taskStatus jx-taskStatus--${status}`} role="img" aria-label={LABELS[status]} data-task-status={status}>
      {status === 'failed' && <CircleAlert />}
      {status === 'running' && <svg width="14" height="14" viewBox="0 0 24 24" aria-hidden="true">
        <circle className="jx-taskSpinnerTrack" cx="12" cy="12" r="9.5" />
        <circle className="jx-taskSpinnerArc" cx="12" cy="12" r="9.5" />
      </svg>}
    </span>
  </Tooltip>;
}
