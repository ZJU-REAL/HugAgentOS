# 环境准备与授权检测

在宜搭工作目录检查 `openyida agent-capabilities --json`。它会报告 CLI 版本、项目目录和授权摘要。若运行环境缺少 CLI 或版本错误，请联系管理员更新沙盒镜像。

通过「插件 → 宜搭低代码平台」进入钉钉授权，并选择目标组织。用 `openyida auth status --json` 核对 `corp_id` 和可用时的 `expires_at`。执行实际写入前先完成所需的只读查询。

访问令牌失效时，OpenYida 可使用当前授权续期。要在写入前主动续期，运行 `openyida auth refresh --json`，然后用只读查询核对授权和组织。刷新令牌失效时，通过插件重新授权。网络故障按错误处理。

`agent-capabilities` 提示项目尚未初始化时，在宜搭工作目录运行 `openyida copy`。
