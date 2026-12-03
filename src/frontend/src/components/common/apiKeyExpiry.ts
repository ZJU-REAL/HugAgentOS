import { t } from '../../i18n';

/** Expiry choice for a new API-Key; 'never' is sent to the backend as null. */
export type ApiKeyExpiry = number | 'never';

export const DEFAULT_API_KEY_EXPIRY: ApiKeyExpiry = 30;

/** Shared by personal, sub-agent and project keys; matches the backend's ALLOWED_EXPIRY_DAYS. */
export function apiKeyExpiryOptions(): { label: string; value: ApiKeyExpiry }[] {
  return [
    { label: t('7 天'), value: 7 },
    { label: t('30 天'), value: 30 },
    { label: t('90 天'), value: 90 },
    { label: t('180 天'), value: 180 },
    { label: t('365 天'), value: 365 },
    { label: t('永不过期'), value: 'never' },
  ];
}

export function expiryToDays(expiry: ApiKeyExpiry): number | null {
  return expiry === 'never' ? null : expiry;
}
