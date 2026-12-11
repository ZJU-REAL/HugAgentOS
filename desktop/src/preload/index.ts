// Exposes only the existing compatibility surface.
//
// The SPA learns everything about the shell from the document the proxy serves:
// `window.__HG_DESKTOP__` (deployment shape) and `window.__HG_PLATFORM__` ({platform:'electron', key})
// are injected into index.html by proxy/spa.ts, and every shell action is
// a /__desktop/* navigation sentinel or a fetch to the proxy. So the preload adds no API: no
// legacy global shim, no generic IPC, no Node access. It stays as the single, sandboxed place to put
// a future compatibility member.
export {};
