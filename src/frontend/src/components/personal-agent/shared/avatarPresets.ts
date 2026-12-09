import { BotMessageSquare, Bird, Cat, Leaf, Panda, Squirrel, Star, Zap } from 'lucide-react';

/** Built-in avatars. The value saved on the agent is `preset:<id>`; uploads are data URLs. */
export const AVATAR_PRESETS = [
  { id: 'robot', Icon: BotMessageSquare }, { id: 'fox', Icon: Squirrel }, { id: 'cat', Icon: Cat }, { id: 'owl', Icon: Bird },
  { id: 'panda', Icon: Panda }, { id: 'star', Icon: Star }, { id: 'bolt', Icon: Zap }, { id: 'leaf', Icon: Leaf },
];

/** Default name, after HugAgentOS. Users rename it in settings or by asking the agent. */
export const DEFAULT_AGENT_NAME = 'Hugo';

/** The built-in avatar chosen, or undefined for an uploaded picture. */
export function presetOf(avatar?: string) {
  if (avatar && !avatar.startsWith('preset:')) return undefined;
  return AVATAR_PRESETS.find(item => item.id === avatar?.slice(7)) || AVATAR_PRESETS[0];
}

/** Square-crop and downscale an uploaded image to a small JPEG data URL. */
export function resizeAvatar(file: File, size = 256): Promise<string> {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(file);
    const image = new Image();
    image.onload = () => {
      const side = Math.min(image.width, image.height);
      const canvas = document.createElement('canvas');
      canvas.width = size; canvas.height = size;
      const context = canvas.getContext('2d');
      if (!context) { URL.revokeObjectURL(url); reject(new Error('Canvas unavailable')); return; }
      context.drawImage(image, (image.width - side) / 2, (image.height - side) / 2, side, side, 0, 0, size, size);
      URL.revokeObjectURL(url);
      resolve(canvas.toDataURL('image/jpeg', 0.86));
    };
    image.onerror = () => { URL.revokeObjectURL(url); reject(new Error('Image unreadable')); };
    image.src = url;
  });
}
