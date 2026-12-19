# API 调用模式参考

## 1. 首选：`apiRequest<T>()` + `unwrapData<T>()`（api.ts）

`apiRequest(path, options?, target?)` 自动拼 `getApiUrl()`、带 `credentials: 'include'`、`Content-Type: application/json`、
公开对话头与混合路由头；非 2xx 统一抛错（401 弹登录、其余
`createApiResponseError`，含后端 message 与 `Retry-After`）；204 返回 `undefined`。

```typescript
import { apiRequest, unwrapData } from '../api';

interface Bookmark { id: string; name: string }

export async function listBookmarks(signal?: AbortSignal): Promise<Bookmark[]> {
  const data = unwrapData<{ items: Bookmark[] }>(await apiRequest('/v1/bookmarks', { signal }));
  return data.items;
}

export async function createBookmark(name: string): Promise<Bookmark> {
  return unwrapData(await apiRequest('/v1/bookmarks', { method: 'POST', body: JSON.stringify({ name }) }));
}
```

- **按领域放 API 函数**：通用聊天/目录类在 `api.ts`；体量大的领域放 `src/api/<domain>.ts`（现有 `agentApi.ts`、`audio.ts`、
  `chatForks.ts`、`chatReruns.ts`、`projectApi.ts`、`projectEnvironment.ts`），组件只调这些函数，不在组件里拼 URL。
- 共享响应类型放 `src/types/<domain>.ts`（`types.ts` 是对它们的 re-export 入口）。
- 支持取消的请求一律接收 `signal?: AbortSignal`，组件卸载时 abort。

## 2. `authFetch()`：需要原始 Response 时

流式响应、文件下载、`FormData` 上传等需要 `Response` 本体时用 `authFetch(input, init)`（同样自动加混合路由头与公开对话头，
401 触发登录）。上传 `FormData` **不要**手动设 `Content-Type`。

```typescript
const form = new FormData();
form.append('file', file);
const r = await authFetch(`${getApiUrl()}/v1/file/upload`, { method: 'POST', body: form });
```

## 3. 桌面混合模式（hybrid dual）路由

- 本机项目 / 本机会话的请求要发到本机执行面：`registerLocalProject` / `registerLocalChat` 登记后，`apiRequest` / `authFetch`
  会按 URL 自动推断并加 `x-hugagent-target` 头；显式场景用 `projectTargetHeaders(projectId)` / `chatTargetHeaders(chatId)`，
  或 `apiRequest(path, opts, 'local' | 'cloud')`。
- **会话作用域的请求**（file-confirm、pending-confirm、user-question 等）必须带上会话/项目目标，否则会误发云端报"会话不存在"。
- 能力面（技能/MCP/插件安装）由 `capabilityTargetHeaders` 处理，业务代码不要自己判断部署模式。

## 6. 聊天流式

发送与续播的编排已经封装在 `useStreaming` / `streamSend` / `streamRecovery` 中，**业务代码不要自己读 SSE**。
需要新增事件时，在 `hooks/chatStream/` 对应 reducer 里加分支（见 `sse-events.md`）。相关函数（api.ts）：

| 函数 | 用途 |
|---|---|
| `getActiveChatRun` / `listActiveChatRuns` / `followChatRun` | 探测与跟随后台 run |
| `cancelChatRun` | 取消 run |
| `steerChatRun` / `getChatRunSteers` / `withdrawChatRunSteer` | 运行中插话 |
| `confirmFileWrite` / `getPendingConfirm` / `listPendingConfirms` | 我的空间写确认（file_confirm） |
| `submitDesignPick` | 建站三选一（design_pick） |
| `answerUserQuestion` / `cancelUserQuestion` / `getPendingUserQuestions` | 问答挂起（user_question） |
| `regenerateMessage` / `editAndRegenerate` | 重新生成 / 编辑重发 |
| `openRunSubscription`（runSubscriptionClient.ts） | `GET /v1/chats/stream/{run_id}/subscription`（快照 + 跟随） |

## 7. 常用端点

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/v1/agents/responses` | 发送一轮（`stream: true` 为 SSE） |
| GET | `/v1/chats/stream/{run_id}/subscription` | 续播订阅（首帧 `run_snapshot`） |
| GET | `/v1/catalog` | 能力目录（技能 / 智能体 / MCP / 知识库） |
| GET | `/v1/chat-modes` | 对话模式（官方 + 我的） |
| GET | `/v1/meta/edition` | CE/EE 版本与能力位（editionStore） |
| GET/POST/PUT/DELETE | `/v1/chats…` | 会话 CRUD、消息、上下文状态 |
| POST | `/v1/file/upload` · `/v1/file/parse` | 上传 / 解析附件 |
| GET | `/v1/memories` | 记忆 |
| GET | `/v1/projects…` | 项目、项目环境、项目 API Key |
| GET | `/v1/workbench…` | 工作台目录、偏好、外部应用 |
| GET | `/v1/plugins/ui-contributions` | 插件界面贡献点 |

以后端路由注册表为准（`src/backend/api/routes/v1/__init__.py`），不要凭记忆写路径。
