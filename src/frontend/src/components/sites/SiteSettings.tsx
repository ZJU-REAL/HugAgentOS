import { useState } from 'react';
import { Button, Form, Input, Segmented, message } from 'antd';
import { updateSite, type SiteItem } from '../../api';
import { EditionSiteVisibilityFields, editionSiteFormValues, editionSiteUpdateFields, getSiteVisibilityOptions, type SiteVisibility } from '../../editionSiteVisibility';
import { t } from '../../i18n';
import { stablePublicOrigin } from '../../stores/deploymentModeStore';
import { SitePasswordField } from './SitePasswordField';

export function SiteSettings({ site, onChanged, onDelete }: { site: SiteItem; onChanged: (site: SiteItem) => void; onDelete: () => void }) {
  const [form] = Form.useForm();
  const [saving, setSaving] = useState(false);
  const visibility = (Form.useWatch('visibility', form) ?? site.visibility) as SiteVisibility;
  const slug = Form.useWatch('slug', form) ?? site.slug;
  const save = async (values: { title: string; slug: string; visibility: SiteVisibility }) => {
    setSaving(true);
    try {
      onChanged(await updateSite(site.site_id, {
        title: values.title.trim(),
        slug: values.slug !== site.slug ? values.slug : undefined,
        visibility: values.visibility,
        ...editionSiteUpdateFields(values.visibility, values),
      }, site.origin));
      message.success(t('已保存'));
    } catch (error) {
      message.error(t('保存失败：') + (error as Error).message);
    } finally {
      setSaving(false);
    }
  };
  return <Form form={form} className="jx-sites-settings" colon={false} requiredMark={false} labelAlign="left" labelCol={{ flex: '96px' }} onFinish={save}
    initialValues={{ title: site.title, slug: site.slug, visibility: site.visibility, ...editionSiteFormValues(site) }}>
    <Form.Item name="title" label={t('标题')} rules={[
      { required: true, message: t('请输入站点标题') }, { whitespace: true, message: t('站点标题不能只包含空格') },
    ]}><Input maxLength={200} /></Form.Item>
    <Form.Item name="visibility" label={t('可见范围')}><Segmented options={getSiteVisibilityOptions()} /></Form.Item>
    <EditionSiteVisibilityFields visibility={visibility} />
    <Form.Item name="slug" label={t('访问地址')} rules={[
      { required: true, message: t('请输入访问地址') },
      { pattern: /^[a-z0-9][a-z0-9-]{1,48}[a-z0-9]$/, message: t('仅支持 3–50 位小写字母、数字或连字符') },
    ]}><Input prefix={`${stablePublicOrigin().replace(/^https?:\/\//, '')}/site/`} /></Form.Item>
    <Form.Item label={t('访问密码')}><SitePasswordField site={site} onChanged={onChanged} /></Form.Item>
    <Form.Item label=" " className="jx-sites-submit"><Button type="primary" htmlType="submit" loading={saving}>{t('保存')}</Button>
      {slug !== site.slug && <span className="jx-sites-hint">{t('修改后旧链接将失效')}</span>}</Form.Item>
    <Form.Item label=" " className="jx-sites-submit"><Button size="small" onClick={onDelete}>{t('删除站点')}</Button></Form.Item>
  </Form>;
}
