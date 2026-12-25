/**
 * 站点链接必须是壳指向的后端的绝对地址：桌面窗口托管在 127.0.0.1 的随机端口上，相对路径
 * 会让「打开站点」和复制走的链接变成只有本机可达的地址。
 */
import assert from 'node:assert/strict';
import '../src/api';
import { installDesktopSocket } from './lib/ts-test-helpers';

const CLOUD = 'https://cloud.example';
const LOCAL = 'http://127.0.0.1:32201';
installDesktopSocket({ provision_mode: 'dual', active_local: false, server_base: CLOUD, local_base: LOCAL });
Object.assign(window, { location: { origin: 'http://127.0.0.1:64414' }, addEventListener() {}, removeEventListener() {} });
const { stablePublicOrigin, useDeploymentModeStore } = await import('../src/stores/deploymentModeStore');

assert.equal(stablePublicOrigin(), CLOUD, '不得落回反代随机端口');
useDeploymentModeStore.setState({ isDesktop: true, provisionMode: 'local_only', serverBase: LOCAL });
assert.equal(stablePublicOrigin(), LOCAL, 'LocalOnly 用壳指向的本机后端');
useDeploymentModeStore.setState({ isDesktop: false, provisionMode: '', serverBase: '' });
Object.assign(window, { location: { origin: 'https://web.example' } });
assert.equal(stablePublicOrigin(), 'https://web.example', 'web 端用页面 origin');
console.log('site public origin tests passed');
