import { presetOf } from './avatarPresets';

/** The agent's avatar: an uploaded picture or a built-in line icon. */
export function PersonalAvatar({ avatar, name, size = 40 }: { avatar?: string; name: string; size?: number }) {
  const preset = presetOf(avatar);
  if (!preset) return <img className="pa-avatar" src={avatar} alt={name} width={size} height={size} />;
  return <span className="pa-avatar" role="img" aria-label={name} style={{ width: size, height: size }}><preset.Icon size={Math.round(size * 0.55)} /></span>;
}
