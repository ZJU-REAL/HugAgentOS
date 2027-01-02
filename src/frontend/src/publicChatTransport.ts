/** The link token rides on the link's own conversation requests; the visitor is the signed-in
 *  account (session cookie). Everything else on the page, such as the settings dialog, runs as
 *  that account, so it must not carry the token. */
interface PublicChatCredential { token: string }
let credential: PublicChatCredential | null = null;
export function setPublicChatCredential(value: PublicChatCredential | null) { credential = value; }

// The routes the server accepts for a link (core/foundation/auth/scoped_access/public_chat.py and the agent/project API scopes).
// chat-modes stays on the link too: the link's composer does not offer the account's own modes.
const LINK_ROUTE = /^(?:\/api)?\/(?:v1\/(?:public-chats|chats|chat-runs|chat-modes|agents\/responses|models\/capabilities|audio|tool-approval|file\/upload)(?:[/?]|$)|files\/)/;

function isLinkRequest(url: string) {
  return LINK_ROUTE.test(new URL(url, window.location.origin).pathname);
}
export function publicChatHeaders(url: string): Record<string, string> {
  return credential && isLinkRequest(url) ? { 'X-Public-Chat': credential.token } : {};
}
export function isPublicChat() { return credential !== null; }
