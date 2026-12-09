import { useState } from 'react';
import { Button, Form, Input } from 'antd';
import { changeMyPassword } from '../../api';
import { t } from '../../i18n';
import { useAuthStore } from '../../stores';

interface PasswordManagementPanelProps {
  /** 首次登录必须换掉默认密码：没有取消 */
  forced?: boolean;
  onChanged?: () => void;
  onCancel?: () => void;
}
interface PasswordFormValues { old_password: string; new_password: string; confirm_password: string }

export function PasswordManagementPanel({ forced = false, onChanged, onCancel }: PasswordManagementPanelProps) {
  const [form] = Form.useForm<PasswordFormValues>();
  const [saving, setSaving] = useState(false);
  const { authUser, setAuthUser } = useAuthStore();

  const submit = async ({ old_password, new_password }: PasswordFormValues) => {
    setSaving(true);
    try {
      await changeMyPassword(old_password, new_password);
      onChanged?.();
      if (authUser) setAuthUser({ ...authUser, must_change_password: false });
    } catch (error) {
      form.setFields([{ name: 'old_password', errors: [t((error as Error).message || '密码修改失败')] }]);
    } finally {
      setSaving(false);
    }
  };

  return <Form form={form} className={`jx-passwordForm${forced ? ' is-forced' : ''}`} layout="horizontal" colon={false} requiredMark={false}
    autoComplete="off" onFinish={values => void submit(values)}>
    <Form.Item name="old_password" label={t('当前密码')} rules={[{ required: true, message: t('请输入当前密码') }]}>
      <Input.Password autoFocus autoComplete="current-password" />
    </Form.Item>
    <Form.Item name="new_password" label={t('新密码')} rules={[{ required: true, message: t('请输入新密码') }, { min: 8, message: t('至少 8 位') }]}>
      <Input.Password autoComplete="new-password" />
    </Form.Item>
    <Form.Item name="confirm_password" label={t('确认新密码')} dependencies={['new_password']} rules={[
      { required: true, message: t('请再次输入新密码') },
      ({ getFieldValue }) => ({ validator: (_, value: string) => !value || getFieldValue('new_password') === value
        ? Promise.resolve() : Promise.reject(new Error(t('两次输入的密码不一致'))) }),
    ]}>
      <Input.Password autoComplete="new-password" />
    </Form.Item>
    <div className="jx-passwordActions">
      <Button type="primary" htmlType="submit" size={forced ? 'middle' : 'small'} block={forced} loading={saving}>{forced ? t('修改并继续') : t('更新密码')}</Button>
      {onCancel && <Button type="text" size="small" disabled={saving} onClick={onCancel}>{t('取消')}</Button>}
    </div>
  </Form>;
}
