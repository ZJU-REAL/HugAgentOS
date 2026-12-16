# Electron shell — module map and rules

Interfaces between areas live in `src/main/contracts/`.

| Area | Folders |
|---|---|
| Runtime | `native/` (N-API: Job Object, credentials, Windows process scan), `src/main/{local-server,payload,process}/` |
| Proxy | `src/main/{proxy,workbench}/` (local reverse proxy, shell pages, events, workbench platform router) |
| Browser host | `src/main/browser-host/` (CDP endpoint for browser workers, render socket for skill scripts, Chrome browser-target emulation), `src/main/windows/browser-{pages,render}.ts` (hidden offscreen pages, relayed loads, PDF), `scripts/render-relay.py` (Playwright's headless shell in the runtime) |
| Session and config | `src/main/{config,session,hybrid,net}/` |
| UI shell | `src/main/{index.ts,app,platform,windows,menu,navigation}/`, `shared/chrome/` (title bars and their drag regions), `shared/pages/download-flyout.html` |
| Update and packaging | `src/main/update/`, `build/`, `electron-builder.config.cjs`, `scripts/` |
| Strings | `src/main/strings/<area>.ts` |
| Shared helpers | `src/main/util/` (error text and step prefixes, atomic file writes, URL trimming, WebSocket frame headers; pure Node, no area imports) |
| Tests | `test/unit/<module>/`, `test/electron/`, `test/parity/`, `test/visual/`, `test/e2e/` |

Rules:

- TypeScript strict, run directly by Node 22+ type stripping: relative imports use the `.ts`
  extension, no enums/namespaces/parameter properties (`erasableSyntaxOnly`).
- Only `platform/` may read `process.platform`. Only `app/ windows/ menu/ platform/
  navigation/ update/install/` may import `electron`. Everything else is pure Node
  with unit tests under `test/unit/<module>/*.test.ts` (`node --test`). `npm run lint` enforces this.
- Chinese user-visible text only in `src/main/strings/` and `desktop/shared/`. `test/parity/*.baseline.json`
  records the wording, window parameters and menus users already know (1.0.5), and
  `node --test test/parity/` checks the shell against it.
- Main-process modules stay under 400 lines each.
- Checks: `npm run typecheck`, `npm run lint`, `npm run test:unit`, `npm run test:electron`,
  `node --test test/parity/`, `npm run test:scripts`, `npm run bundle`.
