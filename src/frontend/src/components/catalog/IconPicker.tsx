import { useState } from 'react';
import { Button, Popover, Segmented, Upload, type UploadProps } from 'antd';
import { t } from '../../i18n';
import { CapabilityIcon } from './CapabilityIcon';

const MAX_UPLOAD_BYTES = 80 * 1024; // 转成 data-URI 后约 107KB，后端上限 200KB

export interface IconChoice { value: string; label: string }

interface IconPickerProps { value?: string; name?: string; groups: Array<{ label: string; choices: IconChoice[] }>; onChange?: (icon: string) => void }

/** 图标选择：图标本身是按钮，点开选一个、上传图片或恢复默认。 */
export function IconPicker({ value = '', name, groups, onChange }: IconPickerProps) {
  const [open, setOpen] = useState(false);
  const [group, setGroup] = useState(groups[0].label);
  const [error, setError] = useState('');
  const pick = (icon: string) => { onChange?.(icon); setOpen(false); setError(''); };
  const beforeUpload: UploadProps['beforeUpload'] = file => {
    if (!/^image\/(svg\+xml|png|jpeg|webp)$/.test(file.type)) { setError(t('只支持 SVG、PNG、JPG、WebP')); return Upload.LIST_IGNORE; }
    if (file.size > MAX_UPLOAD_BYTES) { setError(t('图标要小于 80 KB')); return Upload.LIST_IGNORE; }
    const reader = new FileReader();
    reader.onload = () => pick(String(reader.result || ''));
    reader.onerror = () => setError(t('读取图标失败'));
    reader.readAsDataURL(file);
    return Upload.LIST_IGNORE; // 直接存成 data-URI，不走上传接口
  };
  const choices = (groups.find(item => item.label === group) ?? groups[0]).choices;
  const content = <div className="jx-iconPicker">
    {groups.length > 1 && <Segmented size="small" value={group} onChange={setGroup} options={groups.map(item => item.label)} />}
    <div className="jx-iconPicker-grid">
      {choices.map(item => <Button key={item.value} type="text" title={item.label} aria-label={item.label} aria-pressed={item.value === value}
        className={item.value === value ? 'is-on' : undefined} icon={<CapabilityIcon icon={item.value} size={18} />} onClick={() => pick(item.value)} />)}
    </div>
    {error && <p role="alert">{error}</p>}
    <div className="jx-iconPicker-actions">
      <Upload accept="image/svg+xml,image/png,image/jpeg,image/webp" showUploadList={false} beforeUpload={beforeUpload}>
        <Button size="small">{error ? t('重新选择') : t('上传图片')}</Button>
      </Upload>
      <Button size="small" type="text" onClick={() => pick('')}>{t('恢复默认')}</Button>
    </div>
  </div>;
  return <Popover content={content} trigger="click" open={open} onOpenChange={next => { setOpen(next); if (!next) setError(''); }} placement="bottomLeft" arrow={false}>
    <Button className="jx-iconPicker-trigger" aria-label={t('选择图标')} icon={<CapabilityIcon icon={value} name={name} size={18} />} />
  </Popover>;
}
