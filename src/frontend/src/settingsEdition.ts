import { createElement } from 'react';
import { FileText } from 'lucide-react';
import { t } from './i18n';
import type { AuthUser } from './api';

export { EditionBusinessRules, EditionSettingsContent } from './components/settings/EditionSettings';

export const EDITION_SETTINGS_SECTIONS = [{ id: 'prompts', label: t('提示词管理'), icon: createElement(FileText) }];

export function editionMembershipNames(_authUser: AuthUser | null): string[] {
  return [];
}
