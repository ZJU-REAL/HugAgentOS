import { apiRequest, unwrapData } from '../api';
import { normalizeSuggestedQuestions } from '../utils/pageConfigDefaults';

/**
 * The signed-in user's AI-generated homepage questions; empty while the administrator has them off.
 * They come from the account's cloud conversations, so the desktop app always asks the cloud.
 */
export async function getHomeSuggestions(): Promise<string[]> {
  const data = unwrapData<{ questions?: unknown } | null>(await apiRequest<unknown>('/v1/home-suggestions', undefined, 'cloud'));
  return normalizeSuggestedQuestions(data?.questions, []);
}
