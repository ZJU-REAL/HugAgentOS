# HugAgentOS 桌面客户端（Electron）

把现有 Web 平台封装为桌面客户端（Windows / macOS / Linux x86_64）。
外壳为 TypeScript Electron（`src/main/`，原生 N-API 模块在 `native/`；会话窗口不加载 preload）；
模块划分见 `src/MODULES.md`。
客户端支持两种运行方式：
连接已部署的团队服务器，或在 Windows、macOS 和 Linux 上由客户端离线安装并托管本机 CE 单机服务。
两种方式都通过内置本地反代访问后端。

登录使用**浏览器确认 + 客户端主动领取**：桌面端创建有期限的请求，浏览器登录后显示
账号和核对码，用户确认后由桌面端凭独享密钥查询并领取会话。浏览器无需打开应用，
也不会自动关闭；`hugagent://auth/focus` 仅用于登录完成后将窗口切到前台。

标题栏菜单、窗口控制、脚本和样式集中在 `shared/chrome/`，随包放在 `resources/shared/`，
工作区布局只维护一份。平台差异只出现在 `src/main/platform/`（ESLint 强制）：macOS 原生交通灯
占 28px 安全区，Windows/Linux 使用 32px 自绘栏。

## 架构一图

远程服务器和混合模式共用以下云端认证链路：

```text
桌面 App ──创建请求（独享密钥）──► 后端（5 分钟有效）
    │ 系统浏览器打开 /?desktop_request=<request_id>
    ▼
浏览器登录 → 显示账号、核对码 → 用户点击“确认登录桌面端”
    │ 同源确认
    ▼
后端记录授权结果 ◄── 桌面端凭独享密钥轮询
    │ 领取会话，桌面端保存成功后发送 ack
    ▼
桌面本地反代注入会话 Cookie → 登录完成
```

独享密钥不进入 URL 或浏览器；确认后的授权结果仅允许发起设备领取，回执后清除。
早期的 handoff/redeem（ticket 回跳）接口已移除：0.5.185 起的客户端只用设备登录。

三平台本机服务模式在这条链路前增加一层客户端托管：

```text
首次启动选择“本机模式”
  → 校验安装包内 server-ce.zip 与 runtime-core.tar.gz
  → 原子解压同版本 CE 源码和私有 CPython 3.11 运行时
  → 私有 python src/backend/cli.py serve --host 127.0.0.1 --port 32101
  → 健康检查通过
  → 桌面本地反代继续复用既有登录与 API 转发链路
```

本机服务不需要 Docker、PostgreSQL 或 Redis。它使用 SQLite、进程内 Redis 和宿主子进程
沙箱，定位是个人单机使用，不替代团队生产部署。

## 依赖的后端能力（后端已内置）

- `POST /v1/auth/desktop/requests` 创建；同一路径下的详情、approve/deny、poll/ack/cancel 完成授权
- 新版前端 `desktop_request` 确认逻辑在 `stores/desktopLogin.ts`
- 浏览器确认页的“打开桌面客户端”链接用客户端在 `desktop_scheme` 参数里带来的 URL scheme；没带就不显示

## 前置环境（构建机）

完整离线包携带与 CPU 架构绑定的私有 Python 运行时，所以每个平台的包都在对应系统和架构上构建：
Windows x86_64、macOS Apple Silicon / Intel、Linux x86_64。

- **Node** ≥ 22.18（运行 `.ts` 单元测试需要内置类型剥离；Electron 与 electron-builder 由 `npm ci` 安装）
- **Python** ≥ 3.11（生成单文件 `server-ce.zip` 与 macOS 更新归档）
- **uv**（只在发布构建机解析并安装各平台的锁定 Python 运行时）
- **Rust**（只用于 `native/` 的 N-API 模块：凭据库、Windows Job Object、进程扫描）
- 不需要系统 WebView。Windows 安装器由 electron-builder 自带的
  makensis 3.12 编译；Linux 打 deb 需要 `dpkg-deb`/`fakeroot`（electron-builder 自动处理）。
- 图标在 `build/icons/`（含 `.ico` / `.icns` / PNG）；换品牌 logo
  时按 `build/icons/README.md` 重新生成。

## 配置服务器地址

运行时配置文件 `<应用配置目录>/server.json`（不入库）：

```json
{
  "deployment_mode": "remote",
  "server_base": "https://agent.example.gov.cn",
  "cookie_name": "ic_session",
  "insecure_tls": false
}
```

- `<应用配置目录>`：Windows `%APPDATA%\com.hugagent.desktop`，macOS
  `~/Library/Application Support/com.hugagent.desktop`，Linux `~/.config/com.hugagent.desktop`
- `deployment_mode` 可取 `remote` / `local`；切换本机服务时客户端会把地址固定为
  `http://127.0.0.1:32101`
- 双端模式的工具定义以云端动态 capability manifest 为唯一真源。本机不内置或
  维护工具 schema，只缓存云端当前 revision 的完整脱敏 schema；清单只在登录和
  用户确认同步时刷新，令牌续期不触发对账。侧栏提示先按当前账号比较四类清单与本机
  快照；首次就绪与正常云端 API 活动触发只读检查，每窗口每分钟最多一次，本机合并重复检查，
  不进行空闲轮询。全站变更号不直接触发提示，未知状态不作为有更新；详细行为见
  `document/zh-CN/deployment/windows-deployment.md`《桌面同步提示》
- 混合模式不使用按工具名称保留本机的例外名单，也不提供旧的整桥关闭环境开关；
  定时任务、图表与建站等 MCP 统一按当前账号授权清单解析。定时任务插件
  在授权清单提供相应工具后支持用户明确选择本机或云端执行，并保留独立的任务与回执归属。
  用户配置的
  独立本机 MCP 仍按正常来源选择规则使用。
- Agent 装配不逐个跨公网探测云端 MCP。模型真正选择工具时才调用 JSON 网关，
  云端会按最新用户授权、服务状态、工具 allowlist 和 schema hash 再校验；过期
  快照不会继续执行，也不会压掉本机可用工具或阻塞模型首轮响应
- 本机只接受当前 capability manifest 协议，不包含旧 schema 形态或工具名单的
  兼容分支。已安装旧客户端继续由云端透明 MCP 端点承接，协议演进集中在云端
- 技能同样以云端为真源：本机随同一次清单刷新、同一枚 token 拉取技能清单
  （`/v1/desktop/capability/skills/manifest`，含每个技能的内容哈希），哈希变化的
  技能按需下载并保存到本机能力存储；每次运行固定所用版本，技能列表直接提供该版本的真实
  `SKILL.md` 路径。桌面执行不使用容器技能路径别名，也不在会话目录建立技能映射。
  云端目录以最高优先级注册为技能来源，同 id 的本机内置技能被云端版本覆盖；本机独有的技能保留。
  云端断线沿用上一份快照，切换账号整目录清空
- 清单回答的是「这个账号装了什么」，不是「开着什么」：技能与连接器不论云端当前
  启停一律下发，本机照样装齐——插件的子技能和智能体依赖的技能在云端常是关着的。
  云端的启停只作本机首次落地的初值，之后开关归本机，再同步一次不会翻掉用户在
  本机的选择。管理员在云端停用的能力不在下发范围内，本机也打不开
- 能力中心读的就是本机这份安装登记（`device_capability_installations`），与运行时
  解析同源：显示的即生效的。首轮同步完成前仍读云端，避免渲染一版残缺清单
- 也可用环境变量 `HUGAGENT_SERVER_BASE` 覆盖（优先级高于 server.json，并强制切回远程模式）
- `cookie_name` 无需手填：设备登录时服务端随 token 下发自己的 `SESSION_COOKIE_NAME`，客户端照此改用并写回 server.json
- 内网自签 HTTPS 时把 `insecure_tls` 设为 `true`
- 编译期默认值来自 `JX_*` 构建变量（`scripts/bundle-main.mjs` 用 esbuild `define` 注入，与 `src/main/config/brand.ts` 一一对应），可用 `JX_DEFAULT_SERVER_BASE` 覆盖；发布构建（`HUGAGENT_RELEASE_BUILD=1` 或 CI）未设置 `JX_DEFAULT_SERVER_BASE` 时 `scripts/build-desktop.mjs` 直接失败
- 本机模式的桌面更新源用 `JX_DESKTOP_UPDATE_BASE` 在构建时指定（未设则回退
  `JX_DEFAULT_SERVER_BASE`），也可由 `HUGAGENT_UPDATE_SERVER_BASE` 在运行时覆盖

## 构建 / 运行

```bash
cd desktop
npm ci

# 默认生产构建：完整离线包，包含 CE 源码和当前平台私有 Python 运行时
# Windows → NSIS：release/HugAgentOS_<版本>_x64-setup.exe
# macOS   → release/HugAgentOS_<版本>_{aarch64,x64}.dmg、release/mac*/HugAgentOS.app、
#           release/HugAgentOS_<版本>_<arch>.app.tar.gz（更新包）；不要生成 universal 包
# Linux   → release/HugAgentOS_<版本>_amd64.{AppImage,deb}
npm run build

# 可选云端精简包：不提供本机模式，不携带约 350 MiB 的压缩运行时
npm run build:thin

# 可选「仅混合模式」包：只交付「本机 + 云端」双模式，首启不再让用户选运行模式
JX_DEFAULT_SERVER_BASE=https://你的后端 npm run build:hybrid-only


# 开发调试：先确保 src/frontend 已 npm run build（反代直接 serve dist），再
HUGAGENT_SERVER_BASE=https://你的后端 npm run dev
```

`scripts/build-desktop.mjs <full|thin|update> [--hybrid-only] [--dir]` 依次执行：

1. `scripts/prepare-bundle.mjs`：网页、CE 服务资源与离线运行时（`update` 复用已有 `generated/`）；
   另写 `generated/bundle-flavor.json`（包型）。`update` 会校验 `generated/` 与当前版本、包型一致；
2. `scripts/bundle-main.mjs`：esbuild 把主进程打成 `dist/main/index.cjs`（源码读到而构建未设置的 `JX_*` 一律注入为 undefined，运行时不读用户环境里的同名变量）；
3. 原生模块：`native/build.mjs` 生成 `native/dist/hugagent_native.node`；
4. electron-builder（`electron-builder.config.cjs`），输出到 `release/`（`update` 包为 `release-update/`）；
5. 更新包签名：为 `*-setup.exe`、`*.app.tar.gz`、`*.AppImage`写 minisign `.sig`。

包内资源位于 `resources/`：`web/`、`shared/`、`server-ce.zip`、
`server-ce-manifest.json`、`runtime-core.tar.gz`、`runtime-manifest.json`，另加
`bundle-flavor.json` 与 `native/hugagent_native.node`。应用标识
`com.hugagent.desktop`、产品名（`JX_BRAND_NAME`，默认 `HugAgentOS`）、`hugagent://` 协议、
Windows 安装位置 `%LOCALAPPDATA%\<产品名>` 与快捷方式均与 1.0.x 版相同，已安装用户升级后入口不变。

工程检查（CI 同样执行）：

```bash
npm run typecheck     # TypeScript strict
npm run lint          # ESLint 模块规则 + 单文件 400 行上限（scripts/check-file-size.mjs）
npm run test:unit     # test/unit/**：纯 Node 单元测试
npm run test:scripts  # scripts/*.test.mjs：构建与发布脚本
npm run bundle
```

ESLint 规则（`eslint.config.mjs`）：`process.platform` 只能出现在 `src/main/platform/`；
`electron` 只能在 `app/ windows/ menu/ platform/ chrome/ navigation/ update/install/` 中导入（其余模块只允许类型导入）；中文字面量只能放在 `src/main/strings/`。

### 构建选项：仅交付混合模式

默认打出的包在首次启动时让用户三选一（仅本机 / 仅云端 / 本机 + 云端）。如果这批包本来就
只打算按混合模式交付，可以在构建时关掉这道选择：

```bash
JX_DEFAULT_SERVER_BASE=https://你的后端 npm run build:hybrid-only
# 等价写法（也适用于 build:thin 等其它入口）
JX_DESKTOP_HYBRID_ONLY=1 JX_DEFAULT_SERVER_BASE=https://你的后端 npm run build
```

打开后客户端行为的差别：

- 首启**不问运行模式、也不问服务器地址**，直接展示带动画的初始化页，只有一个「开始初始化」；
- 确认后**不重启应用**——运行形态在内存里已备好，同一个窗口直接切到安装进度页并自动开装；
- 云端地址固定为构建时的 `JX_DEFAULT_SERVER_BASE`。因为不再向用户询问地址，缺这个变量时
  构建脚本会**直接失败**，不会打出一个指向开发默认地址的包；
- 安装器遗留的运行模式选择一律丢弃，菜单里也不再有「更改运行模式」。

默认（不设 `JX_DESKTOP_HYBRID_ONLY`）行为完全不变，三选一初始化页照旧。

### 构建选项：品牌标识

以下构建变量决定已安装用户的数据位置、凭据和更新信任，默认值即 HugAgentOS 现有安装所用的值，
默认构建不需要设置；改动后等同于一个新产品，旧安装的数据、登录和更新不会迁移过去：

| 变量 | 作用 | 默认值 |
|---|---|---|
| `JX_APP_IDENTIFIER` | 应用标识：配置/数据目录名、electron-builder appId、NSIS 目录 | `com.hugagent.desktop` |
| `JX_PROTOCOL_SCHEME` | 唤起应用的 URL 协议（安装器注册、深链只接受该协议） | `hugagent` |
| `JX_DATA_DIR_NAME` | macOS/Linux 主目录下的业务数据目录 | `.hugagent` |
| `JX_CREDENTIAL_PREFIX` | 系统凭据库里会话条目的键名前缀 | `HugAgentOS` |
| `JX_KEYCHAIN_SERVICE` | macOS 钥匙串里会话条目的服务名（Windows 凭据管理器只按键名区分，不用它） | `HugAgentOS Desktop` |
| `JX_SECRET_SERVICE` | Linux Secret Service（`secret-tool`）里会话条目的 `service` 属性 | `HugAgentOS` |
| `JX_PACKAGE_NAME` | Linux 包名与可执行文件名的前缀：`<名>-desktop`（AppImage/deb）、`<名>-uos`（UOS deb，含 `StartupWMClass`） | `hugagent` |
| `JX_UPDATER_PUBLIC_KEY` | 更新包 minisign 公钥（base64 公钥文件）；提供签名私钥时构建会校验两者匹配 | HugAgentOS 更新公钥（key id 28228CD179B81766） |
| `JX_DEFAULT_PROVISION_MODE` | 首启运行模式页的预选项：`local_only` / `cloud_only` / `dual`（本机不支持时退为 `cloud_only`） | `local_only` |
| `JX_BRAND_WEBSITE_URL` | 「访问官网」地址；未设置时不显示该菜单项 | 空 |
| `JX_PRODUCT_NAME` | 壳页面上的产品标题（登录、初始化、关闭确认） | `<品牌名>OS` |
| `JX_BRAND_TAGLINE` | 登录页标语 | `<产品名> AI 智能助手` |

非法取值（如协议名含空格、运行模式拼错）会让构建在打包前失败。

### 构建选项：本机端口命名空间

本机后端、脚本执行服务和内置 MCP 的端口默认是 `32101`、`8900`、`9100–9116`。同一台机器上要
装两个不同品牌的包时，用构建变量把其中一个整体挪走，两边就不会互相抢端口：

| 变量 | 作用 | 默认值 |
|---|---|---|
| `JX_LOCAL_SERVER_PORT` | 本机后端端口 | `32101` |
| `JX_LOCAL_SCRIPT_RUNNER_PORT` | 脚本执行服务端口 | `8900` |
| `JX_LOCAL_MCP_PORT_OFFSET` | 内置 MCP 端口整体偏移 | `0` |

壳把后两者以 `SANDBOX_RUNNER_URL` 和 `HUGAGENT_LOCAL_MCP_PORT_OFFSET` 注入本机后端进程，
后端不再写死端口。升级换过端口后，旧端口上的本机服务按记录的 PID 与安装根回收，不会误伤
同机其它产品。老 `server.json` 里记的旧端口在启动时按当前端口纠正，**不重写配置文件**。

> `JX_*` 构建变量在每次 `npm run build*` 时由 esbuild 重新注入，改了变量值重新打包即生效。

> 平台打包目标都在 `electron-builder.config.cjs`：Windows NSIS、macOS dmg + app、
> Linux AppImage + deb、UOS arm64 deb。Linux 只有 **AppImage 支持自动更新**，deb 仅作首装分发。
> 完整离线包的 Python 运行时与 CPU 架构绑定；构建脚本没有架构选项，
> 只为本机系统与架构打包。Apple Silicon 与 Intel 必须在对应架构构建并分别发布。

> Windows 安装器 `build/nsis/installer.nsi` 基于 MIT 许可的 NSIS 模板（版权声明见
> `build/nsis/LICENSE-nsis-template.txt`）：向导页、简体中文 + 英文且不显示语言选择、按用户安装、
> 卸载时“删除应用程序数据”复选框都与 1.0.x 版相同；`build/nsis/installer-hooks.nsh` 与
> `uninstall-cleanup.ps1` 原样接入，支持 `/S`、`/P`、`/R`、`/UPDATE`、`/ARGS`、`/NS` 与
> `/HUGAGENT_LOCAL`、`/HUGAGENT_REMOTE`、`/HUGAGENT_DELETE_DATA`。覆盖安装 1.0.x 版时会移除
> 旧版遗留的 `web/` 与离线资源文件，数据目录不动。

> `scripts/build-desktop.mjs` 的第一步运行 `scripts/prepare-bundle.mjs`：构建
> 桌面前端、准备 CE 服务树、构建 CE 登录前端、删除构建期 `node_modules`，再把全部服务文件压成
> 单个 `server-ce.zip` 后交给 electron-builder 打包。源代码仓存在
> `scripts/build_ce.py` 时，脚本正常运行生成器并执行开源边界门禁；公开 CE 仓不含生成器，脚本会先
> 校验根目录 `.hugagent-edition` 为 `ce`，再只复制当前已派生 checkout 中的 Git tracked 文件。
> 同时生成与当前系统/架构匹配的 `runtime-core.tar.gz`（内容为 zstd 压缩，沿用原文件名；`scripts/prune-runtime.mjs` 列出裁掉的内容与原因）。dev 模式从仓库内
> `src/frontend/dist` 读取静态资源；终端用户安装或首次启动时不会运行这些构建步骤。

### 跨平台本机服务依赖

本机模式使用独立的 Python 3.11 依赖档案，避免把容器部署专用的
PostgreSQL、云存储和远程沙箱 SDK 安装到最终用户环境：

- `desktop/requirements-desktop.txt` 只声明 SQLite、local storage 和 host script runner
  所需的直接依赖。
- `desktop/requirements-desktop-build.txt` 锁定 CE 归档生成器所需的发布构建依赖；
  由 `uv run` 隔离使用，不进入用户运行时。
- `desktop/requirements-desktop-macos-overrides.txt` 固定两种 Mac 架构与最低系统版本都可用的
  特殊 wheel 版本。
- `desktop/requirements-desktop-{windows,linux,macos-*}-py311.lock` 分别锁定 Windows x86_64、
  Linux x86_64、macOS Intel 和 Apple Silicon 的完整传递依赖。`uv pip sync` 只在发布构建机执行；
  用户机器只校验并解压成品运行时。
- `desktop-bundle.json` 的 `dependency_fingerprint` 标识依赖内容。客户端更新只
  修改源码或前端、且指纹不变时，会复用现有私有 Python 运行时。

修改桌面依赖后，必须在仓库根目录重新生成并提交锁文件：

```bash
npm --prefix desktop run lock:desktop
```

构建脚本会校验锁文件内的输入 SHA-256；锁文件过期时会在耗时的前端构建前失败。
锁生成与运行时构建需要网络；发布后的完整安装包不需要 PyPI、Python、uv 或编译器。

正式发版前需确保工作区干净，并在 Windows PowerShell 设置
`$env:HUGAGENT_RELEASE_BUILD="1"`；此时 CE 生成器不会接受 `--allow-dirty`。版本号用
`npm run version:desktop -- X.Y.Z` 同步更新 `package.json`、`package-lock.json` 与
`native/Cargo.toml`，`prepare-bundle.mjs` 会在耗时构建开始前校验它们一致。公开 CE 的 Desktop Release workflow 会在
启动 Windows x86_64、Linux x86_64、macOS arm64、macOS x86_64 四个原生目标前校验 release tag
必须精确等于 `desktop-v<上述版本号>`；版本或 tag 不一致时不会创建任何平台产物。工作流固定使用
`uv 0.11.33`。macOS 支持固定自签证书和 Developer ID 两种构建方式。

没有 Apple Developer 账号时，按 [macOS 签名与升级](../document/zh-CN/deployment/macos-signing.md)
在 Mac 构建机一次性生成固定自签证书，之后通过持久化的 `signing.py --run npm run build`
入口构建。该入口设置 `HUGAGENT_MACOS_SIGNING_MODE=self-signed`、固定证书指纹并解锁独立钥匙串，
支持 `HUGAGENT_RELEASE_BUILD=1` 和 CI，无需 Apple 账号或公证凭据。
自签包具有稳定代码身份，但未获 Apple 公证，首次下载仍可能有 Gatekeeper 提示。

Developer ID 模式默认启用，需要完整的 `APPLE_SIGNING_IDENTITY` 证书名称和匹配的
`APPLE_TEAM_ID`，发布构建还需公证凭据。CE workflow 用 `vars.MACOS_SIGNING_MODE`
选择模式，必须导入对应证书与私钥；缺失时不降级成临时签名，也不自动生成新身份。
签名变化会改变 macOS 运行时指纹，让构建缓存和客户端替换旧身份签名的运行时。

仅本地测试可同时设置 `HUGAGENT_ALLOW_ADHOC=1`、`APPLE_SIGNING_IDENTITY=-`；
CI 和发布构建禁止该例外。更新包签名用的 `HUGAGENT_UPDATER_PRIVATE_KEY` 独立保留。

应用签名由 electron-builder 的 `mac.sign` 钩子（`scripts/electron-builder-hooks.cjs`）按
`scripts/macos-signing.mjs` 的同一策略完成：hardened runtime，应用 entitlements 为
`audio-input` + `allow-jit`（`build/macos/`），最低系统 12.0，麦克风用途说明在 `electron-builder.config.cjs` 的 `extendInfo`；
Developer ID 发布构建随后用 `@electron/notarize` 公证（沿用 `APPLE_ID`/`APPLE_PASSWORD`/
`APPLE_TEAM_ID` 或 `APPLE_API_KEY`/`APPLE_API_ISSUER`/`APPLE_API_KEY_PATH`）。
钥匙串条目绑定签名身份，升级后不弹授权框的前提是 bundle id 与签名证书都与 1.0.x 版相同。

构建后执行 `npm run verify:macos -- --bundle-dir release/mac-arm64`（Intel 为 `release/mac`），
自签模式使用同一个 `signing.py --run` 入口。验证实际签名、应用标识、固定证书和稳定身份要求；
Developer ID 模式还验证公证票据及 Gatekeeper 状态。CI 全部检查通过后才能发布草稿。
首次从 ad-hoc 切换到固定证书，旧钥匙串条目仍可能要求一次授权。

## 关键文件

| 文件 | 职责 |
|---|---|
| `src/MODULES.md` | 各模块归属与工程规则（必读） |
| `src/main/contracts/*.ts` | 模块之间冻结的接口 |
| `src/main/update/` | 自动更新：清单（`manifest.ts`）、minisign 验签（`minisign.ts`）、预下载（`staging.ts`）、发版通知（`monitor.ts`）、交互流程（`service.ts`）、各平台安装（`install/`） |
| `src/main/strings/` | 外壳全部用户可见文案（与 `test/parity/strings.baseline.json` 逐字一致） |
| `electron-builder.config.cjs` | 全部平台的打包配置；品牌与包型由环境变量注入 |
| `build/` | 打包资源：`icons/`、`nsis/`（移植的向导 + 原 hooks）、`macos/`（entitlements、图标脚本） |
| `scripts/build-desktop.mjs` | 构建入口：prepare-bundle → esbuild → native → electron-builder → 更新包签名 |
| `scripts/minisign.mjs` | 用 `HUGAGENT_UPDATER_PRIVATE_KEY` 生成 minisign `.sig` |
| `scripts/electron-builder-hooks.cjs` | macOS 签名与公证钩子 |
| `scripts/publish-desktop.py` | 发布到后端发布目录（索引格式不变） |
| `scripts/prepare-bundle.mjs` | 发行构建前生成同版本 CE 服务资源、清单和离线运行时 |
| `scripts/build-runtime.mjs` | 用平台锁构建、检查、冒烟测试并归档可迁移的私有 CPython 运行时 |
| `scripts/create-ce-archive.py` | 以稳定顺序把 CE 服务树压缩成 `server-ce.zip` |
| `scripts/create-macos-update.py` | 生成不含 AppleDouble 的 `.app.tar.gz` 更新归档 |
| `requirements-desktop.txt` | 桌面本机服务专用的跨平台直接依赖档案 |
| `requirements-desktop-build.txt` | 桌面发布构建机专用的精确 Python 依赖 |
| `requirements-desktop-macos-overrides.txt` | macOS 双架构兼容性 override |
| `requirements-desktop-*-py311.lock` | 各发行目标的 CPython 3.11 精确依赖锁 |
| `scripts/generate-platform-requirements-locks.mjs` | 重新生成并标记所有平台锁文件 |
| `scripts/ce-payload.mjs` | 在派生 CE 仓校验版本标识并只暂存 tracked tree，源代码仓仍走生成器 |
| `scripts/validate-release-version.mjs` | CI 多平台矩阵启动前校验桌面版本文件与 release tag |

## 本次新增能力（Tier A + 菜单栏 + 一键更新）

- **A2 悬浮快速问答**（`src/main/windows/registry.ts` 的 `toggleQuickAsk` + 前端 `?quickask=1`）：全局快捷键
  **Ctrl+Shift+Space** 唤起/收起一个置顶小窗，加载主前端的紧凑模式（隐藏侧栏/顶栏，复用
  `chatStream.ts` 全部对话能力，零重复实现）。未登录时退化为唤起主窗。
- **A3 一键自动更新**（`src/main/update/`）：菜单「帮助 → 检查更新…」或托盘触发，见下方《自动更新》。
- **A4 托盘增强**：托盘菜单新增「新建对话」「检查更新…」。
- **平台化菜单与标题栏**（`src/main/menu/`、`shared/chrome/`）：Windows/Linux 使用紧凑的一体化窗口菜单，顶部 34px；
  macOS 保留系统菜单和原生交通灯，顶部拖动区为 28px。顶部栏与最左侧模块导航复用前端
  `--module-rail-bg` / `--module-rail-gradient`，按窗口坐标连续绘制；内部侧栏和主内容保留现有配色。
  工作区整体避让顶部，内部侧栏与内容区顶部圆角形成内层工作面。macOS 导航在展开和折叠时均为
  64px，展开另加 280px 内部侧栏；44px 图标按钮保留点击空间，原生窗口按钮由顶部独立安全区避让。窄窗口、加载页和深色主题同步适配，独立壳页面保留原有安全区。
  菜单、窗口拖动、双击最大化和右侧窗口控制继续通过原有导航哨兵执行。
- **视图缩放**（菜单「视图 → 放大 / 缩小 / 实际大小」，或 `Ctrl` + `+` / `-` / `0`、`Ctrl`+滚轮）：
  按浏览器档位调整页面与图标大小，选定档位写入 `prefs.json`，新开窗口与下次启动沿用。系统 DPI
  缩放由 WebView 原生处理，壳层只叠加用户自己的档位；「实际大小」即完全跟随系统显示设置。
  标题栏的缩放动作走 `POST /__desktop/zoom/:mode` 投递，**不能**改用其它菜单项那套导航哨兵——
  哨兵那次「发起即取消」的导航可能把页面缩放复位。
- **设置服务器地址 UI**（菜单「文件 → 设置服务器地址…」）：填后端地址→写回 server.json→重启生效，
  不再必须手改 JSON。
- **本机服务一键安装**（菜单「文件 → 本机服务…」）：Windows、macOS 和 Linux 后端不可达时也会自动
  显示。安装过程完全离线，并提供
  阶段进度、实时日志、失败重试和健康检查；客户端更新携带新 CE 资源时自动升级服务代码，
  业务数据保持不变；升级前自动保留最多三份关键数据库备份，启动失败会回滚源码、运行时和数据。
  远程模式下点击安装会先在当前页面完成安装，服务通过健康检查后才切换
  `server.json` 并重启，避免提前重启造成按钮无响应或安装状态不可见。

> 交互全部走「原生菜单/托盘 → 主进程」或「导航到 `/__desktop/*` 哨兵 → 导航守卫」，不依赖
> 渲染进程 IPC——前端跑在本地反代这个「远程源」上。这是本壳一贯的可靠模式。

## 自动更新（解决「前端一改就要重编译分发」）

桌面端把前端 dist **打进安装包**，所以以往前端/壳一更新就得重新编译、重新分发客户端。现在客户端能
**整包自更新**：检查更新 → 后端拉清单 → 本地验签 → 下载安装 → 重启（新的前端 dist 一并换掉）。

**链路**：`客户端「检查更新」→ <update_base>/api/v1/desktop/latest.json →（有新版）下载安装包 →
pubkey 验签 → 安装 → 重启`。远程模式默认让更新源跟随当前 `server_base`；本机模式改用构建时
`JX_DESKTOP_UPDATE_BASE`（未设时回退 `JX_DEFAULT_SERVER_BASE`），避免向本机 CE 服务查询并不存在的
桌面安装包。后端接口见 `src/backend/features/desktop/api/desktop.py`。

**后台预下载**（`src/main/update/staging.ts`）：客户端收到发版通知（或 30 分钟兜底检查）后立即查清单，
侧边栏随即出现「更新到 x.y.z」；安装包则在 30 分钟内的随机时刻开始、以 4 MB/s 限速下载到应用缓存目录
`updates/`，支持断点续传，下载完验签。用户点「更新」时包已就绪就直接安装重启；没下完则停掉后台下载、
从已下载的位置全速续传。安装前会把包复制到私有临时目录（`<产品名>-<版本>-updater-*`）再验一次签。发布源返回 429/503 时，后台下载
5–15 分钟后重试。后台请求带 `X-Desktop-Update-Mode: background` 头，手动更新不带。

**分发**：Docker 部署下，后端只校验文件名，安装包由前端 nginx 从只读挂载的发布目录直接发送
（`X-Accel-Redirect`，见 `src/frontend/default.conf.template` 的 `/api/v1/desktop/download/`）。
带后台头的下载全站最多 10 个并发、每个 1 MB/s，超出返回 503；手动更新不受这个限制。挂载来自
`docker-compose.yml` 的 `${HOST_STORAGE_PATH}/desktop_release`；自定义了 `DESKTOP_RELEASE_DIR`
时 nginx 找不到文件，会回退到后端发送。安装包 URL 写成对象存储 / CDN 的绝对地址时，下载完全不经过本服务。

**更新器**（`src/main/update/`）：静态清单（`latest.json?target=&arch=`）+ minisign 签名，
不使用 electron-updater/Squirrel；清单格式与 1.0.x 版相同，所以服务端零改动，已安装的 1.0.x 客户端也能直接
自动升级到当前版（Windows `*-setup.exe` 支持 `/P /R` passive 参数；macOS `.app.tar.gz`
的 bundle 名称与标识不变）。安装方式：Windows 以 `/P /R /UPDATE /ARGS` 启动 NSIS 后退出；macOS
解出 `.app` 到同卷临时目录、校验新包满足当前包的签名要求后原子替换并重启；AppImage 原子替换文件。

### 签名密钥（不做则发布构建失败）

更新包签名密钥不变（公钥 `28228CD179B81766`，内置在 `src/main/update/minisign.ts`，
已安装客户端都信任它），**发布构建必须提供签名私钥**：

```bash
export HUGAGENT_UPDATER_PRIVATE_KEY="$(cat <私钥文件>)"   # 或 HUGAGENT_UPDATER_PRIVATE_KEY_PATH
export HUGAGENT_UPDATER_PRIVATE_KEY_PASSWORD=""   # 生成时设了口令就填这里
npm run build
```

`scripts/minisign.mjs` 解密 rsign/minisign 私钥（scrypt）并生成 prehashed `ED` 签名；本地构建
不设私钥时只打包不签名，`HUGAGENT_RELEASE_BUILD=1` 或 CI 下缺私钥直接失败。

> 同一对密钥所有平台共用，客户端用同一个公钥验签。换公钥会让已安装客户端拒绝所有新版本。

> 正式本机版构建须设置 `JX_DESKTOP_UPDATE_BASE` 或 `JX_DEFAULT_SERVER_BASE` 为可发布桌面包的后端地址。

### 发布一个新版本（在后端侧）

后端从 `DESKTOP_RELEASE_DIR`（默认 `/app/storage/desktop_release`）读取发布产物，由
`publish-desktop.py` 写入：`release-index.json` 记录各平台最新版本，安装包按版本、平台和内容哈希命名，
每个平台条目的 `signature` 是对应 minisign `.sig` 文件的内容；`url` 可写裸文件名，后端按请求来源改写成
绝对下载地址。没有索引时，后端读取单个多平台 `latest.json`（如 CE GitHub release 附带的那份）。

发布统一使用仓库内的 `python3 desktop/scripts/publish-desktop.py`（Python 3.8+，
Linux/WSL 或 macOS）。例如：
```bash
python3 desktop/scripts/publish-desktop.py --version 0.5.69 --target darwin-aarch64 \
  --bundle /path/to/bundle/macos --ssh user@release-host --container app-backend
```
Windows 使用 `--target windows-x86_64` 和 `--bundle desktop/release`；支持原有 `--ssh-port`、
`--release-dir`、`--notes` 参数。`--local-dir` 可直接发布到本机目录；
`--dry-run` 在临时目录模拟，不修改发布端（远程模式不读取远端现有清单）。

Linux 目标（`--target linux-*`）取目录里的 `.deb`，没有则取 `.AppImage`。
`--plan` 只读产物，报告选中的包、发布文件名与哈希（`publish-uos.mjs` 用它确认选中的 `.deb`，
并对发布文件名生成旧 desktop-uos 1.0.x 客户端校验的 Ed25519 签名；该条目的 minisign 签名放在
`minisign_signature`，旧客户端迁移完后删除这一过渡）。

客户端通过 `latest.json?target={{target}}&arch={{arch}}` 按平台获取可用版本；
未发布的平台或请求不带 target/arch 时返回 204。不要手写或手拷清单。

发布按文件锁串行处理，上传包通过 SHA-256 校验后才原子切换索引。文件名包含版本、
平台和内容哈希，已发布的同版本同平台不能替换为不同内容；修正安装包必须提升版本号。
单个平台先发布不会删除其他平台或把旧包标成新版本。

`latest.json` 与安装包分发接口**公开无鉴权**（客户端更新器不带 cookie），且已在 license_gate 放行
（过期客户端也能拉到修复版）。发布目录不存在/无清单或请求缺 target/arch 时 `/latest.json` 返回 204，客户端视为「无更新」。

### 小更新包（不带运行时）

自动更新下发不含 Python 运行时的小包；
依赖指纹变化时，新版本首次启动会在停掉旧服务之前，从发布源下载
`runtime-<target>-<fingerprint>.tar.gz`，并用包内 `runtime-manifest.json` 的 sha256 校验。

1. 构建时设 `HUGAGENT_RUNTIME_SOURCE`（发布服务器地址或本地发布目录），同一指纹复用已发布的
   运行时，保证完整包、小包和服务器上的运行时字节一致；未发布过的指纹照常构建。
2. `npm run build` 生成完整包后，`npm run build:update` 复用同一份 `generated/` 生成小包，
   输出到 `release-update/`，文件名带 `-update`。完整包目录 `release/` 不受影响。
3. 一次发布小包、运行时和完整安装包：
   ```bash
   python3 desktop/scripts/publish-desktop.py --target windows-x86_64 \
     --bundle desktop/release-update \
     --runtime-dir desktop/generated \
     --installer-bundle desktop/release \
     --ssh user@release-host --container app-backend
   ```
   带 `-update` 的包必须同时给 `--runtime-dir`；同一指纹已发布过不同字节时发布会失败，
   需用 `HUGAGENT_RUNTIME_SOURCE` 重新构建。网页下载入口优先提供 `installer`（完整离线包）。

混合模式的私有云端也需要发布运行时文件，否则依赖变化的版本会提示用户重试或下载完整安装包。

## 已知注意点

- 每个平台的完整包都在对应系统和架构上构建（离线运行时与平台绑定）；electron-builder 本身
  能在 macOS 上编译 Windows 安装器，但那只用于检查 NSIS 脚本，不能用于发布。
- 默认 `npm run build` 生成完整离线包：携带 `server-ce.zip`、`runtime-core.tar.gz` 和各自清单。
  首次启动只做 SHA-256/平台/依赖指纹校验、安全解压、运行时自检和健康检查，不访问 PyPI，
  不探测或修改系统 Python。`npm run build:thin` 生成仅连接团队服务器的精简包，本机模式会明确禁用。
- Windows 的源码和运行时位于 `%LOCALAPPDATA%\com.hugagent.desktop\local-server\r`，物理目录
  使用完整 SHA-256 的 128-bit 前缀以避开 Win32 长路径限制；`active.json` 仍保存并校验完整指纹。
  业务数据仍在同一 `local-server\data`。交互卸载会询问是否同时删除数据并默认选择“否”；静默自动更新始终
  保留数据。软件分发系统可向卸载器传入 `/HUGAGENT_DELETE_DATA` 明确请求删除数据。
- macOS 的持久数据位于 `~/.hugagent`；源码、私有 Python 和版本目录位于
  `~/Library/Application Support/com.hugagent.desktop/local-server`。`~/.hugagent` 也是命令行版
  （`hugagent-server`）的默认数据目录，已有数据直接沿用。macOS 把 App 拖入废纸篓不会执行卸载钩子，
  因此默认不会删除 `~/.hugagent` 或 Application Support 下的运行环境；确认不再需要后可分别
  手动删除。
- Linux 完整包与 macOS 一样把持久数据统一放在 `~/.hugagent`，运行版本放在应用本地数据目录（与 1.0.x 版相同）；
  AppImage 与 deb 都支持本机模式。Linux x86_64 运行时应在兼容基线系统上构建，避免引入过新的 glibc。
- Linux 托盘依赖 libayatana-appindicator；Wayland 下全局快捷键（Ctrl+Shift+Space）兼容性因桌面
  环境而异。


### 桌面会话与短期能力授权

会话 token 保存到系统凭据库，以安装目录和云端地址共同隔离。Windows 使用
Credential Manager，macOS 使用 Keychain，Linux 使用系统的 `secret-tool`
连接 Secret Service。系统凭据库不可用或被锁定时，本次会话仅存在于内存，
不会写入明文文件；下次启动需要重新登录。
退出会留下不含凭据的 `auth-cleared` 标记，防止凭据库不可用时恢复旧账号。

双模式在配置目录中保存不含凭据的稳定 `device-id`，在设备能力令牌（有效期
10 分钟）到期前一分钟续签，并将设备身份带到能力请求。续签只更新令牌；模型拓扑
带 revision，云端回 304 时本机模型配置不被触碰。启动断网或同步失败时自动重试。
退出会清除本机身份、能力桥并注销云端会话；旧登录和同步请求的迟到响应按会话版本丢弃。

开发环境运行外壳与原生模块测试（无需生成离线运行时包）：

```bash
cd desktop && npm run typecheck && npm run lint && npm run test:unit && npm run test:electron
cd desktop/native && cargo test
```

此检查不覆盖 Windows/macOS 系统凭据库的实机访问，也不执行标记为 ignored 的完整运行时解包测试。

### Windows 卸载文件安全回归

NSIS 默认保留业务数据和顶层 `skills`、`plugins`、`agents`、`mcp.json`、`.capabilities`；仅用户明确选择删除时清理这些目录。卸载前拒绝重定向的应用根和运行目录，清理助手只枚举普通目录，对 junction/reparse point 仅删除链接本身。运行目录仍先原子移走，再由隐藏后台助手清理。

可在 Windows 的独立 TEMP 夹具中运行 `scripts/windows-uninstall-fixture.ps1`，传入新建且名称以 `codex-cap-uninstall-` 开头的 TEMP 直属目录和 `build/nsis/uninstall-cleanup.ps1` 的绝对路径。夹具仅操作其指定目录，覆盖保留/显式删除、联接目标保护、长路径及恢复失败。该检查不运行产品安装器，也不能替代完整的新装、升级、静默更新和交互卸载验收。

### OfficeCLI 随包交付与预览认证

完整桌面依赖包包含 OfficeCLI 1.0.157 原生可执行文件（版本与当前沙箱镜像一致），
由 `native-tools.json` 按五个支持的平台/架构锁定下载地址、大小与 SHA-256。
构建机下载并校验后，将它放到私有 Python 的可执行目录；本机脚本执行服务的清洁 PATH
已包含该目录，因此无需在用户电脑上联网安装或修改系统 PATH。随包保留上游许可证。
构建与安装自检均运行 `officecli --version`，缺失或版本不符直接失败。

依赖指纹覆盖 Python 锁文件、原生工具清单、运行时构建/归档/自检脚本和许可证。
修改这些输入后，下次构建及客户端安装不会复用旧运行时；只改业务源码仍可复用未变更的依赖。
完整包同时携带 Pandoc 3.11 与 LibreOffice 26.2.6。Pandoc 位于私有 Python 可执行目录，
LibreOffice 的完整程序、字体和资源位于运行时的 native/libreoffice；后端优先按运行时清单
查找它们。用户安装客户端时离线解压这些工具，无需另装 Pandoc 或 LibreOffice。
截图仍需要 Chromium。

发布构建机按当前原生平台提取官方 ZIP/TAR、DMG 或 MSI；Windows 使用 MSI 管理映像提取，
Linux 使用 dpkg-deb（仅提取文件），macOS 使用 hdiutil/ditto。不向构建机或用户系统安装
LibreOffice，不注册文件关联。五个平台资产均锁定大小与 SHA-256，并保留许可证及源码链接。
macOS 对嵌套 LibreOffice.app 重新签名并验证封装。工具更新会改变依赖指纹。
构建和安装自检实际执行 Markdown→DOCX→文本及 DOCX→PDF；缺失、版本不符或转换失败即阻止
运行时激活。完整包体积与解压空间会增加。精简包不携带这些工具。
跨架构发行仍须在对应原生构建机完成验证；Linux 构建机需具备 dpkg-deb 及 LibreOffice 所需系统库。

本机文件预览与路径查询均识别桌面桥接身份，访问原文件时保留项目和目录权限检查。
本机预览的 401 不会触发云端退出登录；云端会话过期保持原有登录流程。
HTML 加载失败显示可读提示，正常 HTML 在不允许同源访问的脚本沙箱中预览。

桌面托管的 OfficeCLI 通过 `OFFICECLI_SKIP_UPDATE=1` 关闭后台自更新，版本随客户端依赖包升级。

### 桌面菜单与下载更新

混合模式的“文件”菜单提供“新建对话”“打开文件夹”“退出”。选择文件夹后，会进入绑定该本机项目的新对话；取消选择不改变当前对话。

下载进度窗口不置顶，可使用系统最小化按钮收起，并从任务栏或 Dock 恢复。最小化期间继续下载，进度刷新不会抢回焦点或自动恢复窗口；恢复后显示当前进度。下载完成后仍按原更新流程安装并重启。

“检查更新”和“关于”显示当前桌面版本。启动时会在后台检查新版；有更新时，侧栏帮助图标变为下载按钮。点击后可查看当前版本、目标版本及更新说明，确认后显示下载进度卡片，完成后自动重启。取消或失败可以重试。Windows 更新采用静默安装，不展示安装器界面；开始替换程序时客户端和进度卡片会关闭，再自动打开新版。系统要求的权限提示仍由操作系统决定。

这些交互随新版桌面包交付，旧客户端需要先升级一次才能使用。

桌面新版发现采用持续发布通知。更新服务器每个工作进程共享一个版本清单观察任务，约每 2 秒检查一次文件元数据；清单变化时通知在线客户端，客户端再检查对应平台版本。侧栏复用本机状态事件连接，取消每 2 秒请求状态，相同状态不重复渲染。没有版本变化时只发送约 15 秒一次的连接心跳，另保留约 30 分钟一次的版本校验。

连接中断会退避重连；旧服务器不支持通知时约每 5 分钟检查一次。新旧客户端均保留手动“检查更新”。快速通知需要同时升级发布服务器后端和桌面包；仅升级客户端会使用低频兼容检查。发现新版仍只提示，不会自动下载安装。

更新进度窗通过客户端既有回环服务加载内嵌页面。Windows 发布前应在原生构建机的交互式桌面会话里手动验证：进度窗不置顶、可最小化、最小化期间继续更新进度，恢复后进度显示正确。


### Windows 私有 Bash

Windows 完整安装包携带来自 Git for Windows 2.55.0.5 的私有 Bash、MSYS 运行库和
GNU 文件命令。构建机下载固定资产并校验大小及 SHA-256，用户安装时离线解压到
运行时的 `native/git-bash`，不需要另装 Git、WSL，也不修改系统 PATH。
运行器直接调用私有 `usr/bin/bash.exe`；随包运行时损坏时明确失败，不回退到系统 Git。

构建和安装激活前，使用不含系统 Git 的 PATH 实际运行 Bash，检查中文及带空格目录、
`find/sort/head/cut` 管道、`grep` 搜索与常用文件命令；自检失败阻止该运行时激活。
新增依赖会改变运行时指纹，升级时不会复用旧的缺少 Bash 的依赖包。
非 Windows 平台沿用系统 Bash，精简云端包不携带此运行时。

此修复需要重新构建并分发 Windows 完整客户端；只更新云端后端不能修复已安装的旧包。


原生 Windows 构建机可运行独立验收（输出目录必须尚不存在，保留结果供核验）：

```powershell
python desktop/scripts/verify-windows-bash.py --archive <已下载的固定版本Git归档> --output <新的临时目录>
```

验收使用原有 SHA-256 校验，实际经过打包、搬移、解包后再执行自检；随后临时移走
`grep.exe`，确认自检拒绝缺失依赖，再恢复文件。运行器与自检共享 GNU 命令优先于
Windows System32 的 PATH 顺序。


### 多窗口

Windows、macOS、Linux 的“文件 → 新建窗口”打开一个独立桌面窗口。
快捷键为 Windows/Linux 的 Ctrl+Shift+N、macOS 的 Cmd+Shift+N；UOS Electron 同样支持。
各窗口共享登录、服务器配置和本机服务，菜单、窗口控制及文件夹选择作用于发起窗口。
多个普通窗口可见时关闭一个不会退出客户端；最后一个可见窗口继续遵循关闭到托盘/退出偏好
（macOS 关闭窗口后保留应用）。菜单“退出”仍退出整个应用。


### 对话工作目录

未绑定本地项目时，每个对话使用 `<数据目录>/workspace/.sessions/<会话哈希>/`。
同一对话重复运行使用同一目录，不因空闲自动删除；不同对话使用不同目录。
Bash 的当前目录与文件工具的相对路径基准一致，绝对路径直接指向真实文件，不进行别名改写。
绑定本地项目时，环境上下文用 `project_root` 单独提供项目真实路径；`cwd` 仍为会话目录。
项目命令需要在同一次 Bash 调用中显式 `cd` 到带引号的项目路径，文件工具使用项目绝对路径。
桌面普通会话、自定义模式和子智能体均获得 `environment_context`（cwd、OS、shell、日期、时区与权限快照）。
Windows 当前执行器为随包 Git Bash，因此声明 `shell=bash`，不声明 PowerShell；云端不注入此环境块。

每次命令的执行脚本使用独立临时文件，命令结束仅清理自己的脚本，避免并发覆盖和删除用户同名文件。
技能说明使用当前工作目录内的相对路径；技能自身脚本通过当前技能真实路径启动，不切换到技能目录写产物。
包含空格、中文或 Windows 盘符的路径由命令参数引用处理，不依赖工作区映射。
桌面与容器的路径、技能目录和 runner 工作区规则分别实现；容器继续使用自己的挂载与 My Space 约定。

### macOS 更新归档校验

手动生成 .app.tar.gz 时使用 python3 desktop/scripts/create-macos-update.py --app /path/Example.app --output /path/Example.app.tar.gz --version X.Y.Z。
`npm run build` 会自动生成它（`release/HugAgentOS_<版本>_<arch>.app.tar.gz`）。
不要直接用 macOS 默认 tar 生成更新归档，它可能自动加入 ._* AppleDouble 元数据，导致已安装客户端的更新解包失败。
发布工具会拒绝 AppleDouble 条目、多个应用根目录、路径穿越和与发布版本不一致的 Info.plist。生成归档后再签名，签名后不得改变内容。


## 浏览器确认登录（新版客户端）

新版使用设备绑定的 5 分钟授权请求替代旧方案 B 的凭据回跳。客户端调用
POST /api/v1/auth/desktop/requests，只把返回的 request_id 放入浏览器 URL 的
desktop_request 参数；客户端随机生成的 256-bit device_secret 仅保留于进程内存。
浏览器 GET 请求详情，显示账号与核对码，经同源 POST approve/deny 明确决策。
客户端按 interval 查询 poll，接收后 ack；ack 清除可领取的会话凭据。ack 前同设备
重试只返回同一个结果，避免网络响应丢失使已确认请求失效。取消/退出通过会话纪元阻止迟到结果。

接口属于 CE/EE 共用路由，Redis CAS 保证多 worker 状态转换原子性，内存模式仅供单进程。
`<scheme>://auth/focus`（scheme 为品牌的 `JX_PROTOCOL_SCHEME`）只聚焦窗口，不携带任何认证凭据；
早期的 handoff/redeem ticket 回跳接口已移除。

验证（仓库根目录 / WSL）：

- PYTHONPATH=src/backend .venv/bin/python -m pytest src/backend/tests/features/desktop/test_desktop_device_login.py -q
  （内存和独立 Unix socket Redis；需要 redis-server）。
- cd desktop && npm run typecheck && npm run lint && npm run test:unit && npm run test:electron
- cd desktop/native && cargo test
- cd src/frontend && npm run build && node scripts/test-desktop-login-browser.mjs
  （需要 Playwright，支持 PLAYWRIGHT_MODULE、PLAYWRIGHT_CHROMIUM_EXECUTABLE 指定已有安装）。

浏览器验收启动独立回环测试 API，使用真实构建网页、真实授权 API 和桌面登录控制器。只有上游 SSO 会话由测试夹具提供，不访问真实账号或业务数据库。
此自动测试不代替原生 Edge、系统凭据库、桌面窗口切换和混合模式实际能力同步的发行前验收。

## 应用数据库与 MCP 托管

纯本机模式在启动时初始化独立的 <数据目录>/storage/applications.sqlite。
应用数据库与平台数据库分开保存。静态简历不创建应用；有持久化表单或用户要求的 MCP
才创建应用和数据表。本机 MCP 使用配置的本机后端地址，默认 http://127.0.0.1:32101；
该回环地址只供本机客户端连接，关闭本机服务后不可用。

双端模式的正式站点、表单数据库和 MCP 服务均在云端。本机任务通过当前账号授权的
Sites 网关调用 manage_application；转发失败不回退本机。两个桌面壳的应用管理及 MCP
路由忽略旧 local 标记，避免站点与数据分开保存。界面与对话回执显示固定的后端地址，
不使用桌面窗口的随机端口。数据入口是“站点 → 应用数据库与 MCP 服务”。

本机升级在平台表结构调和前，归档并校验旧 site_kv 和 site_submissions，再删除旧表。
备份位于 <STORAGE_PATH>/migration-backups，可用 SITE_STORAGE_BACKUP_DIR 指定目录。
备份失败会阻止启动，保留原数据；不要删除本机数据库来绕过失败。
中文备份按 UTF-8 保存和读取，重复启动不会重复归档已删除的旧表。
云端仍使用独立应用数据库的显式初始化和标准迁移。

需同时更新桌面内置前端、本机后端和桌面代理。双端还需更新云端后端与 Sites MCP，
启用云端应用数据库，并同步新版 Sites 能力。仅更新网页不会改变已安装的桌面壳。
SQLite 初始化、归档、代理 HTTP 路由及源码测试不代替原生安装包的发行前验收。

桌面升级备份包含 storage/applications.sqlite 及其 WAL/SHM。升级失败时恢复原文件集，删除新版本产生的伴随文件。


### 本机对话中的浏览器

本机对话的浏览器工具在本机执行。插件仍从当前云端账号同步，浏览器运行文件和 Canvas 文件随同一内容哈希下发；运行位置不改变插件的来源。
本机 MCP 使用本机用户、对话编号和所选插件安装编号创建资源。对话不存在、归属不符、插件停用或文件校验失败时停止，不回退到云端浏览器。
已有仅包含定义的插件快照需要重新同步。此修复需要更新云端能力包导出和桌面捆绑后端；只更新云端或网页不会替换旧客户端中的调用路径。


### 工作台共享制品

桌面与 CE 登录网页先构建协议及 SDK，再输出 workbench-build.json 和许可文件。完整包使用 CE 专用锁执行 npm ci。创建 server-ce.zip 前校验共享包制品、版本、许可及锁文件哈希，缺失或漂移即失败。详见 [工作台构建与离线制品](../document/zh-CN/development/workbench-build.md)。


### 语音输入

聊天输入框的麦克风录音后转写为可编辑文字，再由用户发送。服务端需在模型管理中配置 audio 类型并分配 audio_transcription 角色；默认未配置。远程/双端走云端音频服务，纯本机模式使用本机配置。macOS 的 Info.plist 和 microphone.entitlements.plist 提供系统用途声明与签名权限；用户仍需在系统中批准麦克风访问。旧客户端需要更新内置前端；本次代码检查不代表原生录音已验收。详见 [音频模型说明](../document/zh-CN/modules/model-providers.md#语音输入与音频模型)。

### 插件账号连接与宜搭运行时

完整桌面包携带 OpenYida 2026.7.12-1 与 desktop/plugin-clis/package-lock.json 锁定的依赖，
复用 Playwright 随包 Node。构建时由 plugin-cli-runtime.py 使用 npm ci --ignore-scripts
准备依赖；安装激活前在隔离 HOME/PATH 中运行真实 agent-capabilities 和模块导入检查。
清单、脚本和依赖锁计入运行时指纹，已有客户端升级时替换旧运行时。
本机 API 与 Bash 的 openyida 入口使用同一份私有包；Cookie 保存在当前本机用户的持久目录。
混合模式插件详情可分别管理本机和云端连接，凭据不随能力同步。
