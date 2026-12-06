import { t } from '../../i18n';
import { GLYPHS } from './capabilityGlyphs';
import { IconPicker } from './IconPicker';

const groups = [{ label: t('图标'), choices: Object.entries(GLYPHS).map(([key, { label }]) => ({ value: `preset:${key}`, label })) }];

/** 技能图标选择。值为 `preset:<key>`、data-URI 或空（默认）。 */
export function SkillIconPicker({ value, name, seed, onChange }: { value?: string; name?: string; seed?: string; onChange?: (icon: string) => void }) {
  return <IconPicker value={value} name={name || seed} groups={groups} onChange={onChange} />;
}
