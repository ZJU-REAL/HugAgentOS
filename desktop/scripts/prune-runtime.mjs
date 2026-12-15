// What the offline runtime leaves out of the upstream packages it is assembled from.
// Every rule names files no shipped code reads; the smoke tests run on the pruned tree.
import { lstatSync, readdirSync, rmSync } from "node:fs";
import { join } from "node:path";

// The product only calls `soffice --headless --convert-to`. Paths are relative to the shared
// data and program directories, which each platform's LibreOffice package names differently.
const DICTIONARIES = ["*.dic", "*.aff", "th_*", "thes*", "pythonpath"].map((name) => `extensions/dict-*/${name}`);
const LIBREOFFICE_RULES = [
  ["LibreOffice Python and the wizards and macro scripts written in it", {
    darwin: ["Frameworks/LibreOfficePython.framework", "Resources/wizards", "Resources/Scripts/python"],
    other: ["program/python-core-*", "program/libpython3*", "program/python3*.dll", "share/wizards", "share/Scripts/python"],
  }],
  ["LibreOffice help", { darwin: ["Resources/help"], other: ["help"] }],
  // The extensions themselves stay: their hyph_*.dic patterns decide the line breaks of
  // documents with automatic hyphenation.
  ["LibreOffice spelling and thesaurus dictionaries", {
    darwin: DICTIONARIES.map((pattern) => `Resources/${pattern}`), other: DICTIONARIES.map((pattern) => `share/${pattern}`), keep: /^hyph_/,
  }],
  // common/internal stays: HTML import takes its page and paragraph styles from there.
  ["LibreOffice clip art and document templates", {
    darwin: ["Resources/gallery", "Resources/template/common/*"], other: ["share/gallery", "share/template/common/*"], keep: /^internal$/,
  }],
  // Colibre is the default icon theme and the fallback for the others.
  ["LibreOffice icon themes", {
    darwin: ["Resources/config/images_*.zip"], other: ["share/config/images_*.zip"], keep: /^images_colibre\.zip$/,
  }],
  ["LibreOffice Java components (no JRE ships)", {
    darwin: ["Resources/java", "Resources/extensions/nlpsolver"],
    other: ["program/classes", "share/extensions/nlpsolver", "share/extensions/wiki-publisher"],
  }],
  // The Windows installer database holds every language; the other packages are English only.
  ["LibreOffice translations other than Chinese", {
    darwin: [], other: ["program/resource/*", "share/registry/Langpack-*.xcd", "share/registry/res/*.xcd"],
    keep: /^common$|(?:^|[_-])(?:zh[_-](?:CN|TW)|en-US)(?:\.xcd)?$/,
  }],
  // macOS would register these for the user's own documents.
  ["LibreOffice Quick Look and Spotlight plug-ins", { darwin: ["PlugIns", "Library"], other: [] }],
];

// Interactive programs of the Windows-only Bash; local commands have no terminal.
const GIT_BASH_PATTERNS = ["share/vim", "share/mintty", "bin/mintty.exe",
  ...["vim", "vimdiff", "view", "ex", "rvim", "rview"].map((name) => `bin/${name}.exe`)];

const SITE_PACKAGES_RULES = [
  // pip builds source packages with its own isolated setuptools and wheel.
  ["setuptools and wheel", ["setuptools", "setuptools-*", "pkg_resources", "_distutils_hack", "distutils-precedence.pth", "wheel", "wheel-*"]],
  // milvus-lite needs pyarrow, but never Flight RPC or the C++ headers.
  ["pyarrow Flight and headers", ["pyarrow/*flight*", "pyarrow/include", "pyarrow/src"]],
  ["LiteLLM proxy admin web app", ["litellm/proxy/_experimental/out"]],
  ["matplotlib sample data", ["matplotlib/mpl-data/sample_data"]],
];

// Standalone programs wheels put on PATH; the Python packages do not call them.
// Cua Driver's has its own telemetry, update checks and history.
const EXECUTABLES = ["magika", "cua-driver"];

/** Apply every rule; returns `[label, bytes]` for what was removed. */
export function pruneRuntime(root, { platform = process.platform } = {}) {
  const pythonRoot = join(root, "python");
  const report = [];
  const remove = (label, paths) => {
    const bytes = paths.reduce((sum, path) => sum + treeSize(path), 0);
    for (const path of paths) rmSync(path, { recursive: true, force: true });
    if (paths.length) report.push([label, bytes]);
  };

  const libreOffice = platform === "darwin"
    ? join(root, "native", "libreoffice", "LibreOffice.app", "Contents")
    : join(root, "native", "libreoffice");
  for (const [label, rule] of LIBREOFFICE_RULES) {
    const patterns = platform === "darwin" ? rule.darwin : rule.other;
    remove(label, patterns.flatMap((pattern) => glob(libreOffice, pattern, rule.keep)));
  }

  remove("editors and terminal of Git Bash", GIT_BASH_PATTERNS.flatMap((pattern) => glob(join(root, "native", "git-bash", "usr"), pattern)));

  const sitePackages = findDirectories(pythonRoot, (name) => name === "site-packages");
  for (const [label, patterns] of SITE_PACKAGES_RULES) {
    remove(label, sitePackages.flatMap((dir) => patterns.flatMap((pattern) => glob(dir, pattern))));
  }
  remove("test suites of Python packages", sitePackages.flatMap((dir) => findDirectories(dir, isTestDirectory)));
  remove("Cua Driver executable", sitePackages.flatMap((dir) => glob(dir, "cua_driver/bin")));

  const binaries = platform === "win32" ? join(pythonRoot, "Scripts") : join(pythonRoot, "bin");
  const suffix = platform === "win32" ? ".exe" : "";
  remove("unused package executables", EXECUTABLES.flatMap((name) => glob(binaries, name + suffix)));
  // Only programs that embed Python link against this copy of the interpreter.
  if (platform === "darwin") remove("libpython", glob(join(pythonRoot, "lib"), "libpython3.11.dylib"));

  remove("JavaScript source maps", findFiles(join(root, "native", "plugin-clis"), (name) => name.endsWith(".js.map")));
  return report;
}

// The archive stores every mtime as 0, so bytecode compiled on the build machine never
// matches its source after extraction and Python recompiles it anyway.
export function pruneBytecodeCaches(root) {
  const dirs = findDirectories(root, (name) => name === "__pycache__");
  for (const dir of dirs) rmSync(dir, { recursive: true, force: true });
  return dirs.length;
}

// Only directories: some packages have runtime *modules* named test.py (werkzeug, lark_oapi).
// The few runtime references (openpyxl, mpmath) are guarded or sit inside test runners.
const isTestDirectory = (name) => name === "tests" || name === "test";

/** Existing paths matching a relative pattern; `*` matches within one path segment. */
function glob(root, pattern, keep) {
  let found = [root];
  for (const segment of pattern.split("/")) {
    const expression = new RegExp(`^${segment.split("*").map(escapeRegExp).join(".*")}$`);
    found = found.flatMap((dir) => list(dir)
      .filter((entry) => expression.test(entry.name) && !keep?.test(entry.name))
      .map((entry) => join(dir, entry.name)));
  }
  return found;
}

const escapeRegExp = (text) => text.replace(/[.+?^${}()|[\]\\]/g, "\\$&");

function list(dir) {
  try {
    return readdirSync(dir, { withFileTypes: true });
  } catch (error) {
    if (error.code === "ENOENT" || error.code === "ENOTDIR") return [];
    throw error;
  }
}

/** Matching directories below root, without descending into a match or following symlinks. */
function findDirectories(root, matches) {
  return list(root).filter((entry) => entry.isDirectory()).flatMap((entry) => {
    const path = join(root, entry.name);
    return matches(entry.name) ? [path] : findDirectories(path, matches);
  });
}

function findFiles(root, matches) {
  return list(root).flatMap((entry) => {
    const path = join(root, entry.name);
    if (entry.isDirectory()) return findFiles(path, matches);
    return entry.isFile() && matches(entry.name) ? [path] : [];
  });
}

/** Bytes of the regular files in a tree; symlinks are not followed. */
export function treeSize(path) {
  const stat = lstatSync(path);
  if (stat.isDirectory()) return list(path).reduce((sum, entry) => sum + treeSize(join(path, entry.name)), 0);
  return stat.isFile() ? stat.size : 0;
}
