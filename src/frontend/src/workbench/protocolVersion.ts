// The package entry compiles its JSON schemas with ajv when it is evaluated (about 140 KB with uri-js),
// so code on the boot path takes the protocol version from the same schema file the package reads it from.
import host from '@hugagent/workbench-protocol/schemas/host.json';

export const PROTOCOL_VERSION: string = host.protocolVersion;
