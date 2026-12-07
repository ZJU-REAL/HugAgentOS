export const AGENT_RESPONSES_PATH = '/v1/agents/responses';

export function resolveAgentApiEndpoint(options: {
  origin: string; apiBase: string; isDesktop: boolean; local: boolean;
  serverBase: string; localBase: string;
}): string {
  if (options.isDesktop) {
    const base = options.local ? options.localBase : options.serverBase;
    if (!base) return '';
    return `${base.replace(/\/+$/, '')}${options.local ? '' : '/api'}${AGENT_RESPONSES_PATH}`;
  }
  return new URL(`${options.apiBase.replace(/\/+$/, '')}${AGENT_RESPONSES_PATH}`, options.origin).href;
}

const shellQuote = (value: string) => "'" + value.replaceAll("'", "'\\''") + "'";

/** agentId 留空时不传 agent_id（个人密钥走默认智能体）。 */
export function agentApiExamples(endpoint: string, stream: boolean, agentId?: string) {
  const payload = { ...(agentId ? { agent_id: agentId } : {}), chat_id: 'agent-api-demo', message: 'Hello', stream };
  const pythonPayload = Object.entries(payload)
    .map(([key, value]) => `${JSON.stringify(key)}: ${typeof value === 'boolean' ? (value ? 'True' : 'False') : JSON.stringify(value)}`).join(', ');
  // Example values never contain a real key. JSON keeps user-controlled data out
  // of shell snippets; the endpoint comes from configured deployment origins.
  const curl = [
    `curl${stream ? ' -N' : ''} -X POST ${shellQuote(endpoint)}`,
    "  -H 'Authorization: Bearer <YOUR_AGENT_API_KEY>'",
    "  -H 'Content-Type: application/json'",
    `  -d ${shellQuote(JSON.stringify(payload, null, 2))}`,
  ].join(' \\\n');
  const python = [
    'import os',
    'import requests',
    '',
    `payload = {${pythonPayload}}`,
    `with requests.post(${JSON.stringify(endpoint)},`,
    '    headers={"Authorization": "Bearer " + os.environ["AGENT_API_KEY"]},',
    `    json=payload, stream=${stream ? 'True' : 'False'}, timeout=(10, 600)) as response:`,
    '    response.raise_for_status()',
    ...(stream ? [
      '    for line in response.iter_lines(decode_unicode=True):',
      '        if line:',
      '            print(line)',
    ] : ['    result = response.json()', '    print(result["response"])']),
  ].join('\n');
  return { curl, python, payload };
}

/** 模型网关的兼容接口示例。base 是 …/gateway/v1 或 …/gateway/anthropic。 */
export function gatewayApiExamples(base: string, protocol: 'openai' | 'anthropic') {
  const messages = [{ role: 'user', content: 'Hello' }];
  if (protocol === 'openai') {
    const body = { model: '<MODEL>', messages };
    return {
      curl: [
        `curl -X POST ${shellQuote(`${base}/chat/completions`)}`,
        "  -H 'Authorization: Bearer <YOUR_API_KEY>'",
        "  -H 'Content-Type: application/json'",
        `  -d ${shellQuote(JSON.stringify(body, null, 2))}`,
      ].join(' \\\n'),
      python: [
        'import os',
        'from openai import OpenAI',
        '',
        `client = OpenAI(base_url=${JSON.stringify(base)}, api_key=os.environ["API_KEY"])`,
        'completion = client.chat.completions.create(',
        '    model="<MODEL>",',
        '    messages=[{"role": "user", "content": "Hello"}],',
        ')',
        'print(completion.choices[0].message.content)',
      ].join('\n'),
    };
  }
  const body = { model: '<MODEL>', max_tokens: 1024, messages };
  return {
    curl: [
      `curl -X POST ${shellQuote(`${base}/v1/messages`)}`,
      "  -H 'x-api-key: <YOUR_API_KEY>'",
      "  -H 'anthropic-version: 2023-06-01'",
      "  -H 'Content-Type: application/json'",
      `  -d ${shellQuote(JSON.stringify(body, null, 2))}`,
    ].join(' \\\n'),
    python: [
      'import os',
      'import anthropic',
      '',
      `client = anthropic.Anthropic(base_url=${JSON.stringify(base)}, api_key=os.environ["API_KEY"])`,
      'message = client.messages.create(',
      '    model="<MODEL>",',
      '    max_tokens=1024,',
      '    messages=[{"role": "user", "content": "Hello"}],',
      ')',
      'print(message.content[0].text)',
    ].join('\n'),
  };
}
