import { useRef, useState } from 'react';
import { Button, Form, Input, Segmented, Select } from 'antd';
import { ChevronDown, ChevronRight, Lock } from 'lucide-react';
import { t } from '../../i18n';
import { OntologyBuildValidationModal } from '../common/OntologyBuildValidationModal';
import { DetailError, LibraryDetail, useUnsavedGuard } from './library';
import { SkillFiles } from './SkillFiles';
import { SkillIconPicker } from './SkillIconPicker';
import { useSkillEditor } from './useSkillEditor';

interface SkillEditorProps { skillId: string | null; onSaved: (id: string) => void; onClose: () => void }

/** 新建、编辑技能，直接在详情里改。 */
export function SkillEditor({ skillId, onSaved, onClose }: SkillEditorProps) {
  const { form, icon, setIcon, files, refreshFiles, loading, loadError, load, saving, save, buildFailure, setBuildFailure, connectorOptions } = useSkillEditor(skillId, onSaved);
  const [tab, setTab] = useState<'info' | 'files'>('info');
  const [more, setMore] = useState(false);
  const saveFile = useRef<(() => Promise<void>) | null>(null);
  const name = Form.useWatch('display_name', form);
  useUnsavedGuard(() => form.isFieldsTouched());

  return <Form form={form} component={false} layout="vertical" disabled={loading} onFinish={() => void save()} onFinishFailed={({ errorFields }) => { setTab('info'); if (errorFields.some(field => field.name[0] === 'name')) setMore(true); }}>
    <LibraryDetail wide={tab === 'files'} title={<>
      <SkillIconPicker value={icon} name={name} onChange={setIcon} />
      <Form.Item name="display_name" noStyle rules={[{ required: true, whitespace: true, message: t('请输入名称') }]}><Input className="jx-libName" autoFocus={!skillId} aria-label={t('名称')} placeholder={t('技能名称')} maxLength={255} /></Form.Item>
    </>} actions={<>
      <Button type="primary" size="small" loading={saving} disabled={loading || !name?.trim()} onClick={() => (tab === 'files' ? void saveFile.current?.() : form.submit())}>{skillId ? t('保存') : t('创建')}</Button>
      <Button type="text" size="small" disabled={false} onClick={onClose}>{t('取消')}</Button>
    </>}>
      <DetailError reason={loadError} onRetry={() => void load()} />
      {skillId && <div><Segmented value={tab} onChange={setTab} options={[{ value: 'info', label: t('说明') }, { value: 'files', label: files.length ? t('文件 {n}', { n: files.length }) : t('文件') }]} /></div>}
      {skillId && tab === 'files' && <SkillFiles skillId={skillId} files={files} onChanged={refreshFiles} saveRef={saveFile} />}
      <div className="jx-libForm" hidden={tab === 'files'}>
        <Form.Item name="description" label={t('什么时候用')} className="is-full" rules={[{ required: true, whitespace: true, message: t('请填写使用场景') }]}><Input maxLength={2000} placeholder={t('例如：撰写周报时')} /></Form.Item>
        <Form.Item name="instructions" label={t('步骤')} className="is-full" rules={[{ required: true, whitespace: true, message: t('请填写步骤') }]}><Input.TextArea autoSize={{ minRows: 10, maxRows: 24 }} placeholder={t('1. 取上周数据\n2. 按区域算增减\n3. 画趋势图')} /></Form.Item>
        <div className="is-full"><Button type="text" size="small" disabled={false} className="jx-libMore" aria-expanded={more} icon={more ? <ChevronDown /> : <ChevronRight />} iconPlacement="end" onClick={() => setMore(!more)}>{t('更多设置')}</Button></div>
        <div className="jx-libForm is-full" hidden={!more}>
          <Form.Item name="mcp_server_ids" label={t('需要的连接器')}><Select mode="multiple" allowClear optionFilterProp="label" maxTagCount="responsive" options={connectorOptions} /></Form.Item>
          <Form.Item name="tags" label={t('标签')}><Select mode="tags" open={false} suffixIcon={null} tokenSeparators={[',', '，']} maxTagCount="responsive" /></Form.Item>
          <Form.Item name="name" label={t('技能 ID')} rules={[{ required: true, message: t('请输入技能 ID') }, { pattern: /^[a-z0-9_-]{1,63}$/, message: t('仅小写字母、数字、- 和 _，最长 63 位') }]}><Input disabled={!!skillId} suffix={skillId ? <Lock /> : undefined} /></Form.Item>
        </div>
      </div>
      <OntologyBuildValidationModal failure={buildFailure} onClose={() => setBuildFailure(null)} />
    </LibraryDetail>
  </Form>;
}
