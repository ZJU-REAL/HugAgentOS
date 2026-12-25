import { create } from 'zustand';
import { apiRequest, unwrapData } from '../api';
import { normalizeSuggestedQuestions } from '../utils/pageConfigDefaults';

/** How long the homepage waits for the first answer before showing the configured questions. */
const FIRST_ANSWER_WAIT_MS = 1_000;
/** Questions change once a night; a tab left open picks them up on a later homepage visit. */
const REFRESH_AFTER_MS = 60 * 60 * 1_000;

const NO_QUESTIONS: string[] = [];

interface HomeSuggestionsState {
  /** Account everything below belongs to. Readers must compare it with the signed-in user. */
  userId: string | null;
  /** Newest server answer. */
  latest: string[] | null;
  /** What the homepage shows. A late answer waits in `latest` for the next visit, so the list never changes under the pointer. */
  questions: string[];
  /** False only while the homepage still holds its list back for the first answer. */
  settled: boolean;
  fetchedAt: number;
  /** The homepage was opened. */
  visit: (userId: string) => void;
  /** Ask the server now; failures keep the current state. */
  load: (userId: string) => Promise<void>;
}

/** Memory only: these questions reveal what the user has been working on. */
export const useHomeSuggestionsStore = create<HomeSuggestionsState>((set, get) => {
  // Only the most recent request may write, so a previous account's answer never lands.
  let request = 0;
  let loading = 0;

  const adoptUser = (userId: string) => {
    if (get().userId === userId) return;
    request += 1;
    set({ userId, latest: null, questions: NO_QUESTIONS, settled: false, fetchedAt: 0 });
  };

  return {
    userId: null,
    latest: null,
    questions: NO_QUESTIONS,
    settled: false,
    fetchedAt: 0,

    visit: (userId) => {
      adoptUser(userId);
      const { latest, fetchedAt } = get();
      if (latest) set({ questions: latest });
      const inFlight = loading !== 0 && loading === request;
      if (inFlight || Date.now() - fetchedAt < REFRESH_AFTER_MS) return;
      void get().load(userId);
    },

    load: async (userId) => {
      adoptUser(userId);
      const current = ++request;
      loading = current;
      const timer = setTimeout(() => {
        if (current === request) set({ settled: true });
      }, FIRST_ANSWER_WAIT_MS);
      try {
        const latest = await getHomeSuggestions();
        if (current !== request) return;
        // No questions can mean the administrator turned them off: that applies at once.
        const showNow = !get().settled || latest.length === 0;
        set({ latest, fetchedAt: Date.now(), settled: true, ...(showNow ? { questions: latest } : {}) });
      } catch {
        if (current === request) set({ settled: true });
      } finally {
        clearTimeout(timer);
        if (loading === current) loading = 0;
      }
    },
  };
});

async function getHomeSuggestions(): Promise<string[]> {
  const data = unwrapData<{ questions?: unknown } | null>(await apiRequest<unknown>('/v1/home-suggestions', undefined, 'cloud'));
  return normalizeSuggestedQuestions(data?.questions, []);
}
