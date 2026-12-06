import { useEffect, useRef, useState } from 'react';
import { Button, Dropdown } from 'antd';
import { Check, ChevronDown, ChevronUp, X } from 'lucide-react';
import { t } from '../../../i18n';
import { formatHourMinute } from '../../../utils/date';
import { MarkdownHtml } from '../../common/MarkdownHtml';
import { DockButton, DockGroup, DockSlot } from '../../file/viewer';
import { IconButton } from '../../ui';
import type { FileVersion } from './fileVersions';
import { compareUnits, revertSegment, splitUnits } from './compareText';
import './TextChanges.css';

interface TextChangesProps {
  text: string;
  versions: FileVersion[];
  prose: boolean;
  /** Absent when the file cannot be edited: changes can be read but not put back. */
  onChange?: (text: string) => void;
  onClose: () => void;
}

/** What changed since a version seen earlier, with each change revertible on its own. */
export function TextChanges({ text, versions, prose, onChange, onClose }: TextChangesProps) {
  const [base, setBase] = useState(versions[0]);
  const [current, setCurrent] = useState(0);
  const rootRef = useRef<HTMLDivElement>(null);
  const segments = compareUnits(splitUnits(base.content, prose), splitUnits(text, prose), prose);
  const changes = segments.flatMap((segment, index) => segment.kind === 'change' ? [index] : []);
  const shown = Math.min(current, Math.max(0, changes.length - 1));

  useEffect(() => {
    rootRef.current?.querySelectorAll('.jx-textChange')[shown]?.scrollIntoView({ block: 'nearest' });
  }, [shown]);
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => { if (event.key === 'Escape') onClose(); };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [onClose]);

  const render = (units: string[]) => prose
    ? <MarkdownHtml className="jx-md" markdown={units.join('')} /> : <pre>{units.join('').replace(/\n$/, '')}</pre>;
  const step = (delta: number) => setCurrent((shown + delta + changes.length) % changes.length);
  const sourceLabel = (version: FileVersion) => version.source === 'opened' ? t('打开时版本') : version.source === 'saved' ? t('手动保存') : t('外部修改');

  return <div ref={rootRef} className={`jx-textChanges${prose ? ' jx-canvas-prose' : ' is-code'}`}>
    {segments.map((segment, index) => segment.kind === 'same'
      ? <div key={index}>{render(segment.after)}</div>
      : <section key={index} className={`jx-textChange jx-revealHost${changes[shown] === index ? ' is-current' : ''}`}>
        {segment.before.length > 0 && <div className="jx-textChange-before">{render(segment.before)}</div>}
        {segment.after.length > 0 && <div className="jx-textChange-after">{render(segment.after)}</div>}
        {onChange && <Button size="small" className="jx-reveal" onClick={() => onChange(revertSegment(segments, index))}>{t('还原')}</Button>}
      </section>)}
    <DockSlot>
      {changes.length > 0 && <DockGroup label={t('改动')}>
        <IconButton label={t('上一处改动')} icon={<ChevronUp />} onClick={() => step(-1)} />
        <span className="jx-dock-note">{shown + 1} / {changes.length}</span>
        <IconButton label={t('下一处改动')} icon={<ChevronDown />} onClick={() => step(1)} />
      </DockGroup>}
      <DockGroup>
        {changes.length === 0 && <span className="jx-dock-note">{t('暂无改动')}</span>}
        <Dropdown trigger={['click']} placement="top" menu={{ items: [...versions].reverse().map(version => ({
          key: String(version.at), label: formatHourMinute(version.at), extra: version === base ? <Check /> : sourceLabel(version),
          onClick: () => { setBase(version); setCurrent(0); },
        })) }}>
          <DockButton>{t('对比 {time}', { time: formatHourMinute(base.at) })}<ChevronDown /></DockButton>
        </Dropdown>
      </DockGroup>
      <DockGroup>
        {onChange && changes.length > 0 && <DockButton onClick={() => onChange(base.content)}>{t('全部还原')}</DockButton>}
        <IconButton label={t('关闭改动')} icon={<X />} onClick={onClose} className="jx-dock-solo" />
      </DockGroup>
    </DockSlot>
  </div>;
}
