import { Input } from 'antd';

interface LineEditorProps { label: string; value: string; onChange: (text: string) => void; autoFocus?: boolean }

/**
 * Plain text with line numbers. The numbered copy underneath sets the height and the text area lies exactly over it,
 * so a wrapped line keeps its one number and the page scrolls, not the editor.
 */
export function LineEditor({ label, value, onChange, autoFocus }: LineEditorProps) {
  return <div className="pa-lines">
    <div aria-hidden="true">{value.split('\n').map((line, index) => <p key={index} className={/^#{1,6}\s/.test(line) ? 'is-heading' : undefined}><i>{index + 1}</i>{line || '​'}</p>)}</div>
    <Input.TextArea variant="borderless" autoFocus={autoFocus} aria-label={label} value={value} spellCheck={false} onChange={event => onChange(event.target.value)} />
  </div>;
}
