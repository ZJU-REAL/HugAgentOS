# Changes

## 1.1.0

- Add the `/message-bounds` entry (`validateMessage`, `MAX_MESSAGE_BYTES`), shared by the host and the SDK. It does not pull the Schema validator into consumer bundles.
- Add the `/plugin-ui` entry for plugin UI v1/v2 contract types. `/legacy` stays as an alias.
- Wire protocol and Schema version remain 1.0.0.

## 1.0.0

- Introduce versioned workbench application Schema, types, capability validation and shared fixtures.
- Add UI v3 applications and workspace modules without changing UI v1/v2 semantics.
- Bundle the validator for independent offline consumer use.
- Keep the package private and unlicensed for public distribution.
