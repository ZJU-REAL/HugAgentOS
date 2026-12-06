import { Button } from 'antd';
import { t } from '../../i18n';
import { Page } from '../ui';

export function EditionBusinessRules() {
  return null;
}

export function EditionSettingsContent({ activeSection }: { activeSection: string }) {
  return activeSection === 'prompts'
    ? <Page title={t('提示词管理')} width="set"><div><Button type="primary" href="/config">{t('打开提示词管理')}</Button></div></Page>
    : null;
}
