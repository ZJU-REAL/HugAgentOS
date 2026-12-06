import { useState } from 'react';
import { Button, Form, Input, Select, message } from 'antd';
import { t } from '../../i18n';
import { AskCard } from '../ui';

export interface ListingValues { category: string; summary: string; note: string; version: string; tags: string[] }

interface ListingCardProps {
  title: string;
  categories: readonly string[];
  summary?: string;
  /** 上次被驳回的原因 */
  rejected?: string;
  /** 连接器还要填版本和标签 */
  versioned?: boolean;
  onSubmit: (values: ListingValues) => Promise<unknown>;
  onClose: () => void;
}

/** 申请上架：在详情里原地填写。 */
export function ListingCard({ title, categories, summary, rejected, versioned, onSubmit, onClose }: ListingCardProps) {
  const [form] = Form.useForm<ListingValues>();
  const [busy, setBusy] = useState(false);
  const submit = async (values: ListingValues) => {
    setBusy(true);
    try {
      await onSubmit({ category: values.category, summary: (values.summary || '').trim(), note: (values.note || '').trim(), version: values.version, tags: values.tags || [] });
      message.success(t('已提交，等管理员审核'));
      onClose();
    } catch (error) { message.error((error as Error).message || t('提交失败')); }
    finally { setBusy(false); }
  };
  return <AskCard title={rejected ? t('上次没通过：{reason}', { reason: rejected }) : title} actions={<>
    <Button type="primary" size="small" loading={busy} onClick={form.submit}>{rejected ? t('重新提交') : t('提交')}</Button>
    <Button type="text" size="small" onClick={onClose}>{t('取消')}</Button>
  </>}>
    <Form form={form} layout="vertical" className="jx-libForm" initialValues={{ summary, version: '1.0.0' }} onFinish={values => void submit(values)}>
      <Form.Item name="category" label={t('分类')} rules={[{ required: true, message: t('请选择分类') }]}><Select options={categories.map(value => ({ value, label: t(value) }))} /></Form.Item>
      {versioned && <Form.Item name="version" label={t('版本')} rules={[{ required: true, message: t('请输入版本号') }]}><Input maxLength={50} /></Form.Item>}
      <Form.Item name="summary" label={t('市场简介（选填）')}><Input maxLength={200} /></Form.Item>
      {versioned && <Form.Item name="tags" label={t('标签（选填）')}><Select mode="tags" open={false} suffixIcon={null} tokenSeparators={[',', '，']} maxCount={20} /></Form.Item>}
      <Form.Item name="note" label={t('给管理员的备注（选填）')} className="is-full"><Input maxLength={500} /></Form.Item>
    </Form>
  </AskCard>;
}
