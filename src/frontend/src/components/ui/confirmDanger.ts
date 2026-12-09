import type { ReactNode } from 'react';
import { Modal, type ModalFuncProps } from 'antd';
import { t } from '../../i18n';

/** 站内确认框：400 宽、居中、取消是文字按钮。 */
export function confirmAction(props: ModalFuncProps) {
  return Modal.confirm({ cancelText: t('取消'), width: 400, centered: true, ...props, cancelButtonProps: { type: 'text', ...props.cancelButtonProps } });
}

interface ConfirmDangerOptions { title: string; content?: ReactNode; okText?: string; onOk: () => void | Promise<void> }

/** 不可恢复的操作：标题写后果，按钮写动作。 */
export function confirmDanger({ title, content, okText = t('删除'), onOk }: ConfirmDangerOptions) {
  confirmAction({ title, content, okText, okButtonProps: { danger: true }, onOk });
}
