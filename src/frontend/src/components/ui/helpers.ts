import type { ReactNode } from 'react';
import { Modal, type ModalFuncProps } from 'antd';
import { t } from '../../i18n';

export function confirmAction(props: ModalFuncProps) {
  return Modal.confirm({ cancelText: t('取消'), width: 400, centered: true, ...props, cancelButtonProps: { type: 'text', ...props.cancelButtonProps } });
}

interface ConfirmDangerOptions { title: string; content?: ReactNode; okText?: string; onOk: () => void | Promise<void> }

export function confirmDanger({ title, content, okText = t('删除'), onOk }: ConfirmDangerOptions) {
  confirmAction({ title, content, okText, okButtonProps: { danger: true }, onOk });
}

const MODEL_BRANDS: Array<[RegExp, string]> = [
  [/deepseek/, 'deepseek'], [/qwen|dashscope|text-embedding-v\d|gte-rerank|paraformer/, 'qwen'], [/kimi|moonshot/, 'kimi'],
  [/glm|zhipu|bigmodel/, 'zhipu'], [/claude|anthropic/, 'anthropic'], [/gemini/, 'gemini'], [/minimax|abab/, 'minimax'],
  [/azure/, 'azure'], [/bedrock/, 'bedrock'], [/siliconflow|siliconcloud/, 'siliconcloud'], [/ollama/, 'ollama'],
  [/gpt|whisper|text-embedding|(^|\s)o\d\b|^openai$/, 'openai'],
];

export function modelBrand(modelName?: string | null, provider?: string | null): string {
  const find = (text?: string | null) => MODEL_BRANDS.find(([pattern]) => pattern.test((text ?? '').toLowerCase()))?.[1];
  return find(modelName) ?? find(provider) ?? '';
}
