// Platform installers, called only from platform/*.ts `installUpdate`. Each receives a package
// that update/ already verified on a private copy, and never resolves on success.
export { installWin32 } from './win32.ts';
export { installDarwin } from './darwin.ts';
export { installAppImage } from './appimage.ts';
