import { useState, type CSSProperties } from 'react';
import { GLYPHS, glyphKey, isImage } from './capabilityGlyphs';
import { GLYPH_COLORS } from '../../constants/catalog';

interface CapabilityIconProps { icon?: string | null; name?: string; size?: number; /** 没有配置图标、名称也认不出含义时用的图标 */ fallback?: keyof typeof GLYPHS }

/** 智能体、技能、连接器、插件共用的图标：每一项显示它自己配置的彩色图标；没有配置的按名称给一个彩色图标。 */
export function CapabilityIcon({ icon, name = '', size = 18, fallback }: CapabilityIconProps) {
  const value = String(icon || '').trim();
  const [failed, setFailed] = useState('');
  const box: CSSProperties = { width: size, height: size, borderRadius: Math.round(size * .25) };
  if (isImage(value) && failed !== value) return <img className="jx-capIcon" src={value} alt="" loading="lazy" style={box} onError={() => setFailed(value)} />;
  // 头像也可以是一个表情或字
  if (value && !value.startsWith('preset:') && !isImage(value)) return <span className="jx-capIcon jx-capText" style={{ ...box, fontSize: Math.round(size * .7) }} aria-hidden="true">{value}</span>;
  const guessed = glyphKey(value, name);
  const key = guessed === 'doc' && fallback && !value.startsWith('preset:') ? fallback : guessed;
  const Glyph = GLYPHS[key].icon;
  return <span className="jx-capIcon jx-capTile" style={{ ...box, ['--jx-cap-accent' as string]: GLYPH_COLORS[key] }} aria-hidden="true">
    <Glyph strokeWidth={1.8} size={Math.round(size * .62)} />
  </span>;
}
