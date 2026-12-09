import { Modal } from 'antd';
import ProjectAbilityPane from './ProjectAbilityPane';
import { t } from '../../i18n';

/** 对话旁边的运行监控用弹窗改项目能力；项目页里直接在资料栏改。 */
export default function ProjectEnvironmentModal({ projectId, open, onClose }: { projectId: string; open: boolean; onClose: () => void }) {
  return <Modal title={t('项目可用能力')} open={open} onCancel={onClose} footer={null} width={480} centered destroyOnHidden>
    <ProjectAbilityPane projectId={projectId} onSaved={onClose} />
  </Modal>;
}
