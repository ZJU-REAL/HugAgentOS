import type { ReactNode } from 'react';

export interface PreviewChoice<T extends string> { value: T; label: string; preview: ReactNode }

/** 带缩略图的单选：外观和侧边栏排布共用。 */
export function PreviewChoices<T extends string>({ name, legend, value, choices, disabled, onChange }: {
  name: string; legend: string; value: T; choices: PreviewChoice<T>[]; disabled?: boolean; onChange: (value: T) => void;
}) {
  return <fieldset className="jx-previewChoices" disabled={disabled}>
    <legend>{legend}</legend>
    {choices.map(choice => <label key={choice.value} className={`jx-previewChoice${choice.value === value ? ' is-on' : ''}`}>
      <input type="radio" className="jx-previewRadio" name={name} value={choice.value} checked={choice.value === value} onChange={() => onChange(choice.value)} />
      <span className="jx-choiceThumb" aria-hidden="true">{choice.preview}</span>
      <span>{choice.label}</span>
    </label>)}
  </fieldset>;
}
