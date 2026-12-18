# Visual regression of the shell pages

The shell pages (login, run mode, local setup, server address, close confirmation, update progress) are shot
in fixed states and compared pixel by pixel against the committed baseline.

| File | Role |
|---|---|
| `scenes.mjs` | Scenes (page, window size, stubbed shell state, script) and the list of manual checks |
| `shell-pages.mjs` | Renders a page exactly as the desktop proxy serves it (`src/main/proxy/pages.ts` + `chrome.ts`) |
| `scene-server.mjs` | Loopback server: serves a scene and stubs `/__desktop/login/status`, `/__desktop/setup/status`, `/__desktop/events/socket` |
| `capture-baseline.mjs` | Shoots every scene × light/dark in Chromium via Playwright |
| `compare.mjs` | Pixel diff of two shot folders, optional diff images |
| `baseline/darwin/` | macOS baseline of the 1.0.5 release (WebKit, 2× Retina), with `manifest.json` |

## Capture and compare

```bash
PW_MODULE=file://$PWD/desktop/node_modules/playwright/index.mjs \
  node desktop/test/visual/capture-baseline.mjs --platform macos --out /tmp/shots
node desktop/test/visual/compare.mjs desktop/test/visual/baseline/darwin /tmp/shots --report-only --diff /tmp/diffs
```

Set `PLAYWRIGHT_CHROMIUM` to a Chromium executable when Playwright's own browser is not installed. Animations
and transitions are frozen, so a re-shoot reproduces the files byte for byte. Main-window pages use a fixed
1280×800 window; the close confirmation (460×196) and update progress (460×168) windows use their real sizes.

The macOS baseline was rendered by WebKit and the shell now renders with Chromium, so pixel equality is not
possible on macOS: the remaining differences are glyph rasterisation and sub-pixel text offsets (0.06–3.5% per
shot). Use `--report-only`, review every diff image, and record what remains in the acceptance report.

On Windows the baseline and the shell use the same engine, so shots are held to the pixel threshold
(`--max-ratio 0.001`, tolerance 24). Shoot with `--platform windows --channel msedge --scale 1` (and `--scale
1.5`) into `baseline/win32/100` and `baseline/win32/150`.

## Manual checks

`scenes.mjs` → `MANUAL` lists the surfaces that need a backend, native chrome or another OS: the main screen
at every zoom step (`test/e2e/main-screen-macos.mjs` captures it with the native title bar), native menus and
dialogs, quick ask, context menus, the Windows download flyout, NSIS installer pages and the DMG window.
`manifest.json` in each baseline folder repeats the list.
