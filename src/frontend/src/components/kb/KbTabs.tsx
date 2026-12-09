import { Button } from 'antd';

/** 顶条上的一组标签，当前项用灰底。 */
export function KbTabs<Key extends string>({ value, items, onChange }: { value: Key; items: Array<{ key: Key; label: string }>; onChange: (key: Key) => void }) {
  return <div className="jx-kbTabs" role="tablist">{items.map(({ key, label }) => <Button key={key} type="text" size="small" role="tab" aria-selected={key === value}
    className={key === value ? 'is-on' : undefined} onClick={() => onChange(key)}>{label}</Button>)}</div>;
}
