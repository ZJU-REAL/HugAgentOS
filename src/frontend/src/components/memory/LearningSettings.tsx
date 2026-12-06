import { useCallback, useEffect, useState } from 'react';
import { Button, Checkbox, InputNumber, Switch, Table } from 'antd';
import { getEvolutionContributions, getEvolutionPrefs, updateEvolutionPrefs } from '../../api';
import type { EvolutionContributionItem, EvolutionPrefs } from '../../api';
import { t } from '../../i18n';
import { SkeletonLines } from '../common/LoadState';
import { Blank } from '../ui';

const MECHANISMS = [{ key: 'memory', label: '记忆' }, { key: 'skill', label: '技能' }, { key: 'workflow', label: '工作步骤' }];
const KINDS: Record<string, string> = { memory: '记忆', skill: '技能', workflow: '步骤', ontology: '领域规则', prompt: '提示词' };
/** 和对话里的卡片一个说法：没有真正上架就不写已上架。 */
const STATUS: Record<string, string> = { draft: '等你决定', replay_passed: '回放通过', shadow: '影子运行', canary: '灰度中', active: '已上架', retired: '已退役', rejected: '已拒绝', rolled_back: '已回滚' };

type Loaded = Awaited<ReturnType<typeof getEvolutionPrefs>>;
/** 改之前要说清后果的开关，就地问一句。 */
type Asking = 'on' | 'off' | 'auto';

/** 系统从我的对话里学什么、学到了什么。 */
export function LearningSettings() {
  return <div className="jx-learn"><Preferences /><Learned /></div>;
}

function Preferences() {
  const [data, setData] = useState<Loaded>();
  const [error, setError] = useState('');
  const [problem, setProblem] = useState('');
  const [saving, setSaving] = useState(false);
  const [asking, setAsking] = useState<Asking>();
  const load = useCallback(() => { getEvolutionPrefs().then(next => { setData(next); setError(''); }).catch(() => setError(t('学习设置加载失败'))); }, []);
  useEffect(load, [load]);
  if (!data) return error ? <Blank error title={error} action={<Button size="small" onClick={load}>{t('重试')}</Button>} /> : <SkeletonLines rows={5} />;
  const { prefs } = data;

  function patch(change: Partial<EvolutionPrefs>) {
    setAsking(undefined); setProblem(''); setSaving(true);
    setData({ ...data!, prefs: { ...prefs, ...change } });
    updateEvolutionPrefs(change).then(saved => setData({ ...data!, prefs: saved }))
      // 服务端没收下就退回原值，开关不能说谎。
      .catch(() => { setData({ ...data!, prefs }); setProblem(t('保存失败，请重试')); })
      .finally(() => setSaving(false));
  }
  function toggle(key: string, on: boolean) {
    const next = on ? [...new Set([...prefs.mechanisms, key])] : prefs.mechanisms.filter(item => item !== key);
    // 一种都不选等于悄悄停掉，后端不接受；要停就关总开关。
    if (next.length) patch({ mechanisms: next }); else setProblem(t('至少选择一项'));
  }
  const confirm = (text: string, action: string, change: Partial<EvolutionPrefs>, danger = false) => <div className="jx-learnAsk" role="alertdialog" aria-label={text}><span>{text}</span>
    <Button size="small" type="primary" danger={danger} onClick={() => patch(change)}>{action}</Button><Button size="small" type="text" onClick={() => setAsking(undefined)}>{t('取消')}</Button></div>;
  const off = saving || !prefs.enabled;
  return <section aria-label={t('对话学习')} aria-busy={saving}>
    <h2>{t('对话学习')}</h2>
    <label className="jx-learnLine"><Switch size="small" checked={prefs.enabled} disabled={saving} onChange={on => setAsking(on ? 'on' : 'off')} />{t('从我的对话中沉淀能力')}</label>
    {asking === 'on' && confirm(t('你的对话也将用于改进全组织的能力'), t('打开'), { enabled: true })}
    {asking === 'off' && confirm(t('已沉淀的内容会保留，已贡献的对话不会撤回'), t('关掉'), { enabled: false }, true)}
    <div className="jx-learnMore">
      <div className="jx-learnLine">{t('沉淀')}{MECHANISMS.map(item => <Checkbox key={item.key} checked={prefs.mechanisms.includes(item.key)} disabled={off} onChange={event => toggle(item.key, event.target.checked)}>{t(item.label)}</Checkbox>)}</div>
      <div className="jx-learnLine">{t('同类任务出现')}<InputNumber size="small" aria-label={t('提出建议所需次数')} min={2} max={20} value={prefs.min_support} disabled={off} onChange={value => value && patch({ min_support: value })} />{t('次后提出建议')}</div>
      <Checkbox checked={prefs.auto_approve_low_risk} disabled={off} onChange={event => event.target.checked ? setAsking('auto') : patch({ auto_approve_low_risk: false })}>{t('低风险建议自动启用')}</Checkbox>
      {asking === 'auto' && confirm(t('仅限来自你的对话且只影响你的内容'), t('打开'), { auto_approve_low_risk: true })}
      {problem && <span className="jx-learnProblem" role="alert">{problem}</span>}
    </div>
  </section>;
}

function Learned() {
  const [items, setItems] = useState<EvolutionContributionItem[]>();
  const [error, setError] = useState('');
  const load = useCallback(() => { getEvolutionContributions().then(data => { setItems(data.candidates); setError(''); }).catch(() => setError(t('学习记录加载失败'))); }, []);
  useEffect(load, [load]);
  return <section aria-label={t('学习记录')}>
    {error ? <Blank error title={error} action={<Button size="small" onClick={load}>{t('重试')}</Button>} /> : !items ? <SkeletonLines rows={4} />
      : !items.length ? <Blank title={t('暂无学习记录')} />
      : <Table size="small" rowKey="candidate_id" pagination={false} dataSource={items} columns={[
        { title: t('学习记录'), dataIndex: 'summary', render: (summary: string) => summary || t('无说明') },
        { dataIndex: 'target_kind', width: 72, render: (kind: string) => t(KINDS[kind] || kind) },
        { responsive: ['sm'], title: t('我的 / 全部对话'), align: 'right', width: 120, render: (_, item) => item.your_episodes + ' / ' + item.total_evidence },
        { dataIndex: 'status', align: 'right', width: 88, render: (status: string) => t(STATUS[status] || status) },
      ]} />}
  </section>;
}
