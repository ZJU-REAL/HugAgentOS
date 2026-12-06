import { getApiUrl } from '../api';

/** 上传的头像存的是接口路径（/v1/users/…/avatar/raw），要加上接口前缀才取得到。 */
export function resolveAvatarUrl(avatarUrl?: string | null): string {
  if (!avatarUrl) return '/home/default-avatar.svg';
  return avatarUrl.startsWith('/v1/') ? getApiUrl() + avatarUrl : avatarUrl;
}
