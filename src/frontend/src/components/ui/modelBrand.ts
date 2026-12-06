const MODEL_BRANDS: Array<[RegExp, string]> = [
  [/deepseek/, 'deepseek'], [/qwen|dashscope|text-embedding-v\d|gte-rerank|paraformer/, 'qwen'], [/kimi|moonshot/, 'kimi'],
  [/glm|zhipu|bigmodel/, 'zhipu'], [/claude|anthropic/, 'anthropic'], [/gemini/, 'gemini'], [/minimax|abab/, 'minimax'],
  [/azure/, 'azure'], [/bedrock/, 'bedrock'], [/siliconflow|siliconcloud/, 'siliconcloud'], [/ollama/, 'ollama'],
  [/gpt|whisper|text-embedding|(^|\s)o\d\b|^openai$/, 'openai'],
];

/** 按模型名和厂商找标志：先看模型名，兼容接口的厂商名说明不了模型是谁家的。 */
export function modelBrand(modelName?: string | null, provider?: string | null): string {
  const find = (text?: string | null) => MODEL_BRANDS.find(([pattern]) => pattern.test((text ?? '').toLowerCase()))?.[1];
  return find(modelName) ?? find(provider) ?? '';
}
