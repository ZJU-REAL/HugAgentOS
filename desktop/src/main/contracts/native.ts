// Contract: the Rust N-API module desktop/native → hugagent_native.node.
// Loaded only from platform/ via platform/native-loader.ts.
// Functions not available on the current OS throw.

export interface NativeModule {
  // Windows Job Object: KILL_ON_JOB_CLOSE.
  jobCreate(): number; // returns handle id
  jobAssign(job: number, pid: number): void;
  jobTerminate(job: number): void;
  /** Close the job handle ; the kernel then ends whatever is left in it. */
  jobClose(job: number): void;

  // Credentials: Windows CredMan GENERIC / LOCAL_MACHINE, user "desktop-session", named by the
  // key alone (service ignored); macOS Keychain generic password of `service` (Brand.keychainService)
  // and `key`. Linux has none (platform/linux.ts uses secret-tool).
  credentialRead(service: string, key: string): string | null;
  credentialWrite(service: string, key: string, secret: string): void;
  credentialDelete(service: string, key: string): void;

  // Windows process scan for stale local servers.
  findProcessesByExecutable(executablePath: string): number[];
}
