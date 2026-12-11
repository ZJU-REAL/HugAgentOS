// The offline runtime is a native payload: a desktop package is only built for the CPU
// architecture and OS of the build machine (no universal or cross-architecture builds).
const NATIVE_TARGETS = {
  "win32:x64": "windows-x86_64",
  "darwin:arm64": "darwin-aarch64",
  "darwin:x64": "darwin-x86_64",
  "linux:x64": "linux-x86_64",
  "linux:arm64": "linux-aarch64",
};
const ARCH_FLAGS = { "--x64": "x64", "--arm64": "arm64", "--ia32": "ia32", "--armv7l": "armv7l", "--universal": "universal" };

/** electron-builder architecture requested on the command line (`--arch <a>`, `--x64`, …). */
export function requestedArch(args) {
  const requested = new Set();
  for (const [index, argument] of args.entries()) {
    if (ARCH_FLAGS[argument]) requested.add(ARCH_FLAGS[argument]);
    if (argument.startsWith("--arch=")) requested.add(argument.slice("--arch=".length));
    if (argument === "--arch") {
      if (!args[index + 1] || args[index + 1].startsWith("-")) throw new Error("--arch requires an architecture.");
      requested.add(args[index + 1]);
    }
  }
  if (requested.size > 1) throw new Error(`Build one architecture at a time: ${[...requested].join(", ")}`);
  return [...requested][0] ?? null;
}

export function validateDesktopBuildTarget(args, platform = process.platform, arch = process.arch) {
  const native = NATIVE_TARGETS[`${platform}:${arch}`];
  if (!native) throw new Error(`Unsupported desktop release builder: ${platform}/${arch}`);
  const requested = requestedArch(args);
  if (requested && requested !== arch) {
    throw new Error(
      `The offline runtime is native to ${native}; cannot package it for ${requested}. ` +
        "Build a separate installer on the matching OS and CPU architecture.",
    );
  }
  return native;
}
