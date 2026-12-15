import assert from "node:assert/strict";
import { existsSync, mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";

import { pruneBytecodeCaches, pruneRuntime, treeSize } from "./prune-runtime.mjs";

function fixture(t, files) {
  const root = mkdtempSync(join(tmpdir(), "runtime-prune-"));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  for (const file of files) {
    mkdirSync(join(root, file, ".."), { recursive: true });
    writeFileSync(join(root, file), "x");
  }
  return root;
}

/** Every `kept` path survives pruning and every `removed` one is gone. */
function assertPruned(t, platform, kept, removed) {
  const root = fixture(t, [...kept, ...removed]);
  const before = treeSize(root);
  const report = pruneRuntime(root, { platform });
  assert.deepEqual(kept.filter((path) => !existsSync(join(root, path))), [], "kept files were removed");
  assert.deepEqual(removed.filter((path) => existsSync(join(root, path))), [], "files survived pruning");
  assert.equal(report.reduce((sum, [, bytes]) => sum + bytes, 0), before - treeSize(root));
}

const sitePackages = (site) => ({
  kept: [
    `${site}/werkzeug/test.py`, `${site}/jinja2/tests.py`, `${site}/numpy/testing/__init__.py`,
    // `python -m pip install` is the documented way to add a package.
    `${site}/pip/__main__.py`,
    `${site}/pyarrow/libarrow.2500.dylib`, `${site}/pyarrow/libarrow_substrait.2500.dylib`,
    `${site}/litellm/proxy/_types.py`, `${site}/wheel_helper/__init__.py`,
  ],
  removed: [
    `${site}/pandas/tests/test_frame.py`, `${site}/scipy/stats/tests/test_stats.py`, `${site}/posthog/test/test_client.py`,
    `${site}/setuptools/__init__.py`, `${site}/setuptools-83.0.0.dist-info/METADATA`, `${site}/distutils-precedence.pth`,
    `${site}/pyarrow/libarrow_flight.2500.dylib`, `${site}/pyarrow/_flight.so`, `${site}/pyarrow/include/arrow/api.h`,
    `${site}/litellm/proxy/_experimental/out/index.html`, `${site}/cua_driver/bin/cua-driver`,
  ],
});

test("macOS: keeps what conversions read and removes the rest of LibreOffice", (t) => {
  const office = "native/libreoffice/LibreOffice.app/Contents";
  const site = sitePackages("python/lib/python3.11/site-packages");
  assertPruned(t, "darwin", [
    ...site.kept,
    `${office}/MacOS/soffice`, `${office}/Resources/fonts/truetype/a.ttf`,
    // Hyphenation patterns change line breaks; internal templates style imported HTML.
    `${office}/Resources/extensions/dict-en/hyph_en_US.dic`, `${office}/Resources/extensions/dict-en/dictionaries.xcu`,
    `${office}/Resources/template/common/internal/html.oth`, `${office}/Resources/config/images_colibre.zip`,
    "python/lib/python3.11/unittest/test/test_case.py", "python/bin/pandoc", "python/bin/uv",
    "native/plugin-clis/node_modules/a/index.js",
  ], [
    ...site.removed,
    `${office}/Frameworks/LibreOfficePython.framework/Python`, `${office}/Resources/help/en-US/a.html`,
    `${office}/Resources/extensions/dict-en/en_US.dic`, `${office}/Resources/extensions/dict-fr/thes_fr.dat`,
    `${office}/Resources/template/common/presnt/a.otp`, `${office}/Resources/config/images_colibre_svg.zip`,
    `${office}/PlugIns/QuickLookPreview.appex/a`, "python/bin/magika", "python/bin/cua-driver",
    "python/lib/libpython3.11.dylib", "native/plugin-clis/node_modules/a/index.js.map",
  ]);
});

test("Linux and Windows: the same rules apply to their LibreOffice and Python layouts", (t) => {
  const office = "native/libreoffice";
  const shared = {
    kept: [`${office}/share/extensions/dict-en/hyph_en_US.dic`, `${office}/share/template/common/internal/html.oth`,
      `${office}/share/config/images_colibre.zip`],
    removed: [`${office}/program/python-core-3.12.13/lib/os.py`, `${office}/program/libpython3.12.so.1.0`, `${office}/share/wizards/a.py`, `${office}/program/classes/unoil.jar`, `${office}/help/en-US/a.html`,
      `${office}/share/gallery/a.sdg`, `${office}/share/config/images_breeze.zip`],
  };
  const linux = sitePackages("python/lib/python3.11/site-packages");
  assertPruned(t, "linux", [...linux.kept, ...shared.kept, `${office}/program/soffice`,
    // The Linux interpreter may be linked against it.
    "python/lib/libpython3.11.so.1.0"], [...linux.removed, ...shared.removed, "python/bin/magika"]);
  const windows = sitePackages("python/Lib/site-packages");
  assertPruned(t, "win32", [...windows.kept, ...shared.kept, `${office}/program/soffice.com`, "python/python311.dll", "python/Scripts/uv.exe",
    ...["program/resource/common/a", "program/resource/zh_CN/a", "program/resource/zh_TW/a", "share/registry/main.xcd",
      "share/registry/Langpack-zh-CN.xcd", "share/registry/Langpack-en-US.xcd", "share/registry/res/registry_zh-TW.xcd",
      "share/registry/res/fcfg_langpack_en-US.xcd"].map((path) => `${office}/${path}`),
    "native/git-bash/usr/bin/bash.exe", "native/git-bash/usr/bin/perl.exe", "native/git-bash/usr/share/licenses/vim/license.txt"],
    [...windows.removed, ...shared.removed, "python/Scripts/magika.exe", 
      ...["program/python312.dll", "program/resource/de/a", "share/registry/Langpack-de.xcd", "share/registry/Langpack-ca-valencia.xcd",
        "share/registry/res/registry_de.xcd", "share/registry/res/fcfg_langpack_en-GB.xcd"].map((path) => `${office}/${path}`),
      "native/git-bash/usr/bin/vim.exe", "native/git-bash/usr/share/vim/vim91/filetype.vim"]);
});

test("removes every __pycache__ without following symlinks", (t) => {
  const root = fixture(t, [
    "lib/python3.11/__pycache__/os.cpython-311.pyc",
    "lib/python3.11/site-packages/numpy/__pycache__/__init__.cpython-311.pyc",
    "lib/python3.11/site-packages/numpy/__init__.py",
  ]);
  const outside = fixture(t, ["__pycache__/keep.pyc"]);
  symlinkSync(outside, join(root, "linked"));

  assert.equal(pruneBytecodeCaches(root), 2);
  assert.equal(existsSync(join(root, "lib/python3.11/__pycache__")), false);
  assert.ok(existsSync(join(root, "lib/python3.11/site-packages/numpy/__init__.py")));
  assert.ok(existsSync(join(outside, "__pycache__/keep.pyc")));
});
