import { useState } from 'react';
import { Button, Dropdown, Input, Popover, message } from 'antd';
import { ChevronDown, Search, User } from 'lucide-react';
import { createKBSpace, polishKBDescription, updateKBSpace } from '../../api';
import { t } from '../../i18n';
import type { KBIndexMode, KBItem, WikiGranularity } from '../../types';
import IndexModePicker from './IndexModePicker';

interface KbEditorProps {
  /** 没有就是新建 */
  item?: KBItem;
  /** 新建时可选的范围 */
  visibilities?: Array<'private' | 'public'>;
  onSaved: (id?: string) => void;
  onCancel?: () => void;
}

const VISIBILITY = { private: t('仅自己可见'), public: t('所有人可见') };
const failure = (error: unknown) => void message.error(error instanceof Error ? error.message : String(error));

/** 新建知识库，或改它的名称、简介和用途。 */
export function KbEditor({ item, visibilities = ['private'], onSaved, onCancel }: KbEditorProps) {
  const [name, setName] = useState(item?.name ?? '');
  const [desc, setDesc] = useState(item?.desc ?? '');
  const [visibility, setVisibility] = useState(visibilities[0]);
  const [modes, setModes] = useState<KBIndexMode[]>(item?.index_modes?.length ? item.index_modes : ['rag']);
  const [granularity, setGranularity] = useState<WikiGranularity>('standard');
  const [extraction, setExtraction] = useState('');
  const [content, setContent] = useState('');
  const [busy, setBusy] = useState<'save' | 'polish' | null>(null);

  async function run(kind: 'save' | 'polish', action: () => Promise<void>) {
    setBusy(kind);
    try { await action(); } catch (error) { failure(error); } finally { setBusy(null); }
  }
  const save = () => run('save', async () => {
    const wiki = modes.includes('wiki') ? { granularity, extraction_instructions: extraction.trim() || undefined, content_instructions: content.trim() || undefined } : undefined;
    if (item) {
      await updateKBSpace(item.id, { name: name.trim(), description: desc.trim(), index_modes: modes, wiki_config: wiki });
      onSaved(item.id);
    } else {
      const created = await createKBSpace(name.trim(), desc.trim() || undefined, undefined, undefined, visibility, modes, wiki);
      onSaved(typeof created.kb_id === 'string' ? created.kb_id : typeof created.id === 'string' ? created.id : undefined);
    }
  });
  const polish = () => run('polish', async () => {
    const text = await polishKBDescription(name.trim(), desc.trim() || undefined);
    if (text) setDesc(text); else void message.warning(t('简介生成失败，请稍后重试'));
  });
  const use = modes.includes('wiki') ? (modes.includes('rag') ? t('检索和 Wiki') : t('仅 Wiki')) : t('检索');

  return <form className="jx-kbEditor" aria-label={item ? t('改名和简介') : t('新建知识库')} onSubmit={event => { event.preventDefault(); if (name.trim()) void save(); }}>
    <div className="jx-kbEditorContext">
      {!item && (visibilities.length > 1 ? <Dropdown trigger={['click']} menu={{ selectable: true, selectedKeys: [visibility], items: visibilities.map(key => ({ key, label: VISIBILITY[key] })),
        onClick: ({ key }) => setVisibility(key as typeof visibility) }}>
        <Button type="text" size="small" icon={<User />}>{VISIBILITY[visibility]}<ChevronDown /></Button>
      </Dropdown> : <span><User />{VISIBILITY[visibility]}</span>)}
      <Popover trigger="click" placement="bottomLeft" arrow={false} content={<IndexModePicker value={modes} onChange={setModes} granularity={granularity} onGranularityChange={setGranularity}
        extractionInstructions={extraction} onExtractionInstructionsChange={setExtraction} contentInstructions={content} onContentInstructionsChange={setContent} />}>
        <Button type="text" size="small" icon={<Search />}>{use}<ChevronDown /></Button>
      </Popover>
    </div>
    <div className="jx-kbEditorBody">
      <Input variant="borderless" autoFocus value={name} maxLength={255} placeholder={t('知识库名称')} aria-label={t('知识库名称')} onChange={event => setName(event.target.value)} />
      <Input.TextArea variant="borderless" value={desc} maxLength={500} autoSize={{ minRows: 1, maxRows: 6 }} placeholder={t('简介（选填）')} aria-label={t('知识库简介')} onChange={event => setDesc(event.target.value)} />
      <footer>
        <Button type="text" size="small" disabled={!name.trim()} loading={busy === 'polish'} onClick={() => void polish()}>{t('AI 润色')}</Button>
        {desc && <span>{desc.length} / 500</span>}
        <i />
        {onCancel && <Button type="text" onClick={onCancel}>{t('取消')}</Button>}
        <Button type="primary" htmlType="submit" disabled={!name.trim()} loading={busy === 'save'}>{item ? t('保存') : t('新建')}</Button>
      </footer>
    </div>
  </form>;
}
