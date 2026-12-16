// The cloud session cookie. Its name comes from the server with each login (config cookie_name).

/** RFC 6265 cookie-name token. */
const COOKIE_NAME = /^[!#$%&'*+.^_`|~0-9A-Za-z-]{1,128}$/;

/** Whether `name` can go into a Cookie header. */
export function isCookieName(name: string): boolean {
  return COOKIE_NAME.test(name);
}

/** The `Cookie` header value carrying the session token. */
export function sessionCookie(cookieName: string, token: string): string {
  return `${cookieName}=${token}`;
}
