import { useState } from 'react';
import { Button, Segmented } from 'antd';
import { t } from '../../i18n';
import { projectApiExample } from '../../utils/projectApiExamples';
import { ApiCode } from './ApiCode';

type Way = 'key' | 'cookie' | 'project' | 'agent';

/** 快速开始：接口定义里没有鉴权、401 和返回格式的说明，写在这里。 */
export function AuthGuide() {
  const [way, setWay] = useState<Way>('key');
  const [streaming, setStreaming] = useState(true);
  const base = `${window.location.origin}/api/v1`;
  const call = `${base}/agents/responses`;
  const curl = way === 'project' ? projectApiExample(call, '<PROJECT_ID>', streaming) : [
    `curl${streaming ? ' -N' : ''} -X POST '${call}'`,
    way === 'cookie' ? "  -H 'Cookie: jx_session=<SESSION>'" : "  -H 'Authorization: Bearer sk-jx-<YOUR_API_KEY>'",
    "  -H 'Content-Type: application/json'",
    `  -d '{"chat_id": "demo", "message": "${t('你好')}", "stream": ${streaming}}'`,
  ].join(' \\\n');
  const notes: Record<Way, string> = {
    key: t('密钥以你的身份调用，拥有与你相同的权限。'),
    cookie: t('登录后由浏览器自动携带，无需手动设置。'),
    project: t('在项目页右上角创建项目密钥。'),
    agent: t('在智能体详情中创建，仅可访问该智能体。'),
  };
  return <main>
    <section className="jx-apiGuide">
      <h1>{t('快速开始')}</h1>
      <ol>
        <li><h2>{t('创建 API-Key')}</h2>
          <p><Button type="primary" onClick={() => window.open('/settings/apikey', '_blank')}>{t('创建')}</Button><span>{t('如无此入口，请联系管理员开通 API-Key 权限')}</span></p></li>
        <li><h2>{t('选择调用方式')}</h2>
          <Segmented value={way} onChange={setWay} options={[{ value: 'key', label: 'API-Key' }, { value: 'cookie', label: t('会话 Cookie') }, { value: 'project', label: t('项目密钥') }, { value: 'agent', label: t('智能体密钥') }]} />
          <dl><dt>{t('地址')}</dt><dd>{base}</dd><dt>{t('鉴权')}</dt><dd>{way === 'cookie' ? 'Cookie: jx_session' : 'Authorization: Bearer sk-jx-…'}</dd></dl>
          <p>{notes[way]}</p></li>
        <li><h2>{t('运行示例')}</h2><p>{t('返回回答即表示调用成功')}</p>
          <h2>{t('返回 401')}</h2><p>{t('未携带密钥，或密钥无效、已停用、已过期')}</p></li>
      </ol>
    </section>
    <aside>
      <ApiCode title="cURL">{curl}</ApiCode>
      <ApiCode title={t('返回')} tools={<Segmented size="small" value={streaming} onChange={setStreaming} options={[{ value: true, label: t('流式') }, { value: false, label: t('一次返回') }]} />}>
        {streaming ? 'data: {"type": "text", "delta": "…"}\ndata: [DONE]' : '{\n  "response": "…"\n}'}</ApiCode>
      <ApiCode title={t('管理接口响应格式')}>{'{\n  "code": 10000,\n  "message": "Success",\n  "data": {},\n  "trace_id": "…",\n  "timestamp": 0\n}'}</ApiCode>
    </aside>
  </main>;
}
