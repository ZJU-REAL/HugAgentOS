// Platform installers, called only from platform/*.ts `installUpdate`. Each receives a package
// that update/ already verified on a private copy and resolves once the app must exit.
export { installWin32 } from './win32.ts';
export { installDarwin } from './darwin.ts';
export { installAppImage } from './appimage.ts';
