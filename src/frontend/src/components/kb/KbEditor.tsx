import { useState } from 'react';
import { Button, Form, Input, Modal, Segmented, message } from 'antd';
import { createKBSpace, polishKBDescription, updateKBSpace } from '../../api';
import { t, tCtx } from '../../i18n';
import type { KBIndexMode, KBItem, WikiGranularity } from '../../types';
import IndexModePicker from './IndexModePicker';

interface KbEditorProps {
  /** 没有就是新建 */
  item?: KBItem;
  /** 新建时可选的范围 */
  visibilities?: Array<'private' | 'public'>;
  onSaved: (id?: string) => void;
  onCancel: () => void;
}

const VISIBILITY = { private: t('仅自己可见'), public: t('所有人可见') };
const failure = (error: unknown) => void message.error(error instanceof Error ? error.message : String(error));

function KbEditorForm({ item, visibilities = ['private'], onSaved, onCancel }: KbEditorProps) {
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

  return <Form layout="vertical" className="jx-kbEditor" onFinish={() => { if (name.trim() && !busy) void save(); }}>
    <Form.Item label={t('名称')} required>
      <Input autoFocus value={name} maxLength={255} placeholder={t('知识库名称')} aria-label={t('知识库名称')} onChange={event => setName(event.target.value)} />
    </Form.Item>
    <Form.Item label={<span className="jx-kbEditorLabel">{t('简介')}
      <Button type="link" size="small" disabled={!name.trim()} loading={busy === 'polish'} onClick={() => void polish()}>{t('AI 润色')}</Button>
    </span>}>
      <Input.TextArea value={desc} maxLength={500} showCount autoSize={{ minRows: 3, maxRows: 8 }} placeholder={t('简介（选填）')} aria-label={t('知识库简介')}
        onChange={event => setDesc(event.target.value)} />
    </Form.Item>
    {!item && visibilities.length > 1 && <Form.Item label={t('可见范围')}>
      <Segmented value={visibility} onChange={setVisibility} options={visibilities.map(key => ({ value: key, label: VISIBILITY[key] }))} />
    </Form.Item>}
    <Form.Item label={tCtx('kb', '用途')}>
      <IndexModePicker value={modes} onChange={setModes} granularity={granularity} onGranularityChange={setGranularity}
        extractionInstructions={extraction} onExtractionInstructionsChange={setExtraction} contentInstructions={content} onContentInstructionsChange={setContent} />
    </Form.Item>
    <div className="jx-kbEditor-actions">
      <Button type="text" onClick={onCancel} disabled={busy === 'save'}>{t('取消')}</Button>
      <Button type="primary" htmlType="submit" disabled={!name.trim()} loading={busy === 'save'}>{item ? t('保存') : t('新建')}</Button>
    </div>
  </Form>;
}

/** 新建知识库，或改它的名称、简介和用途：弹出一张卡片填写。 */
export function KbEditor(props: KbEditorProps) {
  return <Modal open centered destroyOnHidden width={520} footer={null} title={props.item ? t('编辑知识库') : t('新建知识库')} onCancel={props.onCancel}>
    <KbEditorForm {...props} />
  </Modal>;
}
