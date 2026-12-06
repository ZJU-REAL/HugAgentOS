import { Box, Hash } from 'lucide-react';

/** 已有的第三方产品标志，文件在 public/home/logos。 */
const LOGOS = new Set(['alibabacloud', 'anthropic', 'azure', 'bedrock', 'deepseek', 'dingtalk', 'feishu', 'gemini', 'kimi', 'minimax',
  'ollama', 'openai', 'qwen', 'siliconcloud', 'wechat', 'wecom', 'zhipu']);
/** 单色标志在深色界面里反白 */
const MONO = new Set(['anthropic', 'minimax', 'ollama', 'openai']);

/** 第三方产品标志；没有对应标志时用单色线条图标。 */
export function BrandLogo({ name, size = 20 }: { name: string; size?: number }) {
  if (name === 'slack') return <Hash size={size} aria-hidden="true" />;
  if (!LOGOS.has(name)) return <Box size={size} aria-hidden="true" />;
  return <img className={`jx-brandLogo${MONO.has(name) ? ' is-mono' : ''}`} src={`/home/logos/${name}.svg`} width={size} height={size} alt="" />;
}
