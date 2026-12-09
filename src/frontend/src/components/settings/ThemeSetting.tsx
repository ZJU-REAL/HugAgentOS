import { t } from '../../i18n';
import { useUIStore } from '../../stores';
import type { ThemeMode } from '../../theme';
import { PreviewChoices, type PreviewChoice } from './PreviewChoices';

const pane = (tone: 'light' | 'dark') => <span className={`jx-previewPane jx-previewPane--${tone}`}>
  <span className="jx-previewNav"><i /><i /><i /><i /></span>
  <span className="jx-previewBody"><i /><i /><i /></span>
</span>;

export function ThemeSetting() {
  const { themeMode, setThemeMode } = useUIStore();
  const choices: PreviewChoice<ThemeMode>[] = [
    { value: 'light', label: t('浅色'), preview: pane('light') },
    { value: 'dark', label: t('深色'), preview: pane('dark') },
    { value: 'system', label: t('跟随系统'), preview: <>{pane('light')}{pane('dark')}</> },
  ];
  return <PreviewChoices name="theme-mode" legend={t('外观')} value={themeMode} choices={choices} onChange={setThemeMode} />;
}
