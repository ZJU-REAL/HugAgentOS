// Engineering rules of the Electron shell (see src/MODULES.md):
// - only src/main/platform/ may read process.platform;
// - only app/ windows/ menu/ platform/ chrome/ navigation/ update/install/ and src/preload import electron;
// - Chinese user-visible literals only in src/main/strings/ (and desktop/shared/, which is HTML).
// The 400-line module limit is checked by scripts/check-file-size.mjs (npm run lint).
import tseslint from "typescript-eslint";

const PLATFORM = {
  selector: "MemberExpression[object.name='process'][property.name='platform']",
  message: "Only src/main/platform/ may read process.platform; use the PlatformAdapter.",
};
const CHINESE = [
  {
    selector: "Literal[value=/[\\u3400-\\u9fff\\uff00-\\uffef\\u3000-\\u303f]/]",
    message: "User-visible Chinese text belongs in src/main/strings/ (the wording in test/parity/strings.baseline.json).",
  },
  {
    selector: "TemplateElement[value.raw=/[\\u3400-\\u9fff\\uff00-\\uffef\\u3000-\\u303f]/]",
    message: "User-visible Chinese text belongs in src/main/strings/ (the wording in test/parity/strings.baseline.json).",
  },
];
const ELECTRON = {
  paths: [{
    name: "electron", allowTypeImports: true,
    message: "Pure-Node module: reach the UI through ShellHost (contracts/shell.ts).",
  }],
};
const ELECTRON_ALLOWED = [
  "src/main/app/**", "src/main/windows/**", "src/main/menu/**", "src/main/platform/**",
  "src/main/chrome/**", "src/main/navigation/**", "src/main/update/install/**", "src/preload/**",
];

export default tseslint.config(
  { ignores: ["dist/**", "release/**", "release-update/**", "node_modules/**", "native/**", "generated/**", "scripts/**", "build/**", "test/**", "shared/**"] },
  {
    files: ["src/**/*.ts"],
    languageOptions: { parser: tseslint.parser, sourceType: "module" },
    plugins: { "@typescript-eslint": tseslint.plugin },
    rules: {
      "no-restricted-syntax": ["error", PLATFORM, ...CHINESE],
      "@typescript-eslint/no-restricted-imports": ["error", ELECTRON],
    },
  },
  { files: ELECTRON_ALLOWED, rules: { "@typescript-eslint/no-restricted-imports": "off" } },
  { files: ["src/main/platform/**"], rules: { "no-restricted-syntax": ["error", ...CHINESE] } },
  { files: ["src/main/strings/**"], rules: { "no-restricted-syntax": ["error", PLATFORM] } },
);
