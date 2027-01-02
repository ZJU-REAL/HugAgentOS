# Canvas & Artifacts

> Last updated: July 29, 2026

Files produced during conversations (AI-generated reports, charts, spreadsheets, code-execution outputs) are unified in HugAgentOS under the **Artifact** abstraction: the backend provides persistent storage with a permission-checked download channel, while the frontend offers two viewing / editing surfaces (the data canvas and My Space), plus one-click public share links. This page covers the whole pipeline: how artifacts are produced, where they are stored, where to view them, how to edit them, and how to share them.

Personal canvas editing, the artifact center, and chat sharing are all **Community Edition (CE)**; **real-time multi-user canvas collaboration** is Enterprise Edition (license feature `canvas_collab`), and cloud storage (S3 / OSS) is Enterprise Edition (`cloud_storage`).

## Data canvas

The data canvas is a slide-out panel on the right of the chat UI (`src/frontend/src/components/canvas/CanvasPanel.tsx`), opened by clicking an attachment card in chat (`components/chat/MessageArtifacts.tsx`) or a file in My Space (`components/myspace/MySpacePanel.tsx`). The panel picks a renderer per file type:

| File type | Rendering | Editable |
|---|---|---|
| `.xlsx` / `.xls` | **Univer online spreadsheet** (see below) | ✅ cell / formula editing with save-back |
| `.docx` / `.doc` | docx preview rendering | read-only |
| `.pdf` | embedded PDF preview | read-only |
| `.pptx` / `.ppt` | converted preview | read-only |
| Images | direct display | read-only |
| Text / code (txt, md, csv, json, py, …) | text rendering | read-only |
| `.html` | HTML preview | read-only |

Panel state is managed by `stores/canvasStore.ts` (`openCanvas` / `closeCanvas` / `updateArtifact`; `openSeq` distinguishes "new file opened" from "same file refreshed after save").

File actions in preview headers and cards reserve enough width for their labels. Long filenames use ellipsis while download and open controls remain on one line. On phones, the space import dialog stacks the file list above the preview, with separate scrolling areas.

### Right panel controls and split view

When no content is selected, expanding the panel shows New tab. The new-tab surface fills the available panel width in fullscreen.
The top-right controls are Split, Fullscreen, and Collapse. Split creates two side-by-side panes.
Each pane selects its own tabs and edits files independently. A tab appears in only one pane; new content opens in the focused pane.
Drag the divider to resize, use the arrow keys while it is focused, or double-click it to restore equal widths.
Merge panes restores a single pane. Press Esc to exit fullscreen. The conversation's panel button reopens a collapsed panel.
Actions that discard unsaved edits ask for confirmation.

File tabs use a compact layout with a separate path and actions row underneath.
Local files show an authorized native path and offer refresh, applicable save actions, and a system application menu.
If no application is associated, the file can be revealed in its folder.
Cloud files show their actual My Space or team-space path and a download action.
Unfiled or unavailable locations have explicit states; server filesystem paths are never shown.
Long paths preserve the filename suffix and expose the full path on hover. Refresh asks before discarding unsaved edits.
Each split pane owns its tabs; merging panes reunites their tabs.

### Large-file preview protection

Online preview limits are lower than upload limits because an Office archive can
consume much more memory after it is decompressed into DOM or canvas objects.
The canvas and the **Import from My Space** preview use these default safety
limits:

| File type | Online preview limit |
|---|---:|
| Text, Markdown, HTML, JSON, and CSV | 2 MB |
| Excel | 8 MB |
| Word and PowerPoint | 20 MB |
| Images | 25 MB |
| PDF | 30 MB |
| Audio and video | Browser metadata streaming; JavaScript doesn't read the complete file |

When a known file size exceeds its limit, the UI doesn't start the preview and
keeps a download action available. If a response doesn't provide a reliable
`Content-Length`, text, Word, PowerPoint, and Excel readers still count streamed
bytes and cancel the response at the limit. Switching files or closing the
preview also aborts in-flight requests.

CSV and Excel previews in the import pane render only the first 200 rows and 50
columns. The data canvas parses Excel files in a dedicated Web Worker and
converts only populated cells instead of walking every empty coordinate in the
declared sheet range. Online editing loads at most 100,000 populated cells with
an effective range of at most 100,000 rows and 512 columns. Files beyond these
limits show a local-download prompt while the main page remains responsive.

### Univer spreadsheet integration

`components/canvas/sheet/UniverSpreadsheet.tsx` handles online xlsx editing:

1. A Web Worker parses the file with SheetJS (the `xlsx` package), walks only
   populated cells, and converts them into Univer's sparse `IWorkbookData`
   format with multiple sheets, number / boolean / formula cells, and merged
   ranges.
2. At runtime it dynamically `import('@univerjs/presets')` plus `@univerjs/preset-sheets-core` (with the zh-CN locale) to render the spreadsheet — **only the free core preset is actually loaded**.
3. After editing, `exportXlsx()` produces a new xlsx File which `CanvasPanel` writes back to the same `file_id` via `api.ts::overwriteFile`; a dirty flag drives the Save button.

> Real-time collaborative editing is an Enterprise Edition capability (`Feature.CANVAS_COLLAB`, `edition_ee/licensing/features.py`). Note that `src/frontend/package.json` still declares the `@univerjs/preset-sheets-advanced` dependency (Univer's commercially licensed preset) — runtime code never imports it, and per the open-sourcing plan the CE-derived tree must not ship it.

## Artifact center (My Space)

### How artifacts are produced and persisted

During a streamed turn, files produced by tools first enter the per-conversation **workspace** (`core/agent/loop/pinned_files.py`); only files that are explicitly **pinned** are written to the `artifacts` table at end of turn by `core/workspace/files/artifacts/service.py::persist_artifacts` — this strict workspace gate keeps temporary intermediates from polluting My Space.

Physical storage is managed by `core/workspace/files/artifacts/store.py`, dual-mode by `STORAGE_TYPE`:

- `local` (default, Community Edition): files are written under `${STORAGE_PATH:-result}/artifacts/` with a local JSON index (`index.json`), served via FileResponse.
- `oss` (Enterprise Edition, `cloud_storage`): files are uploaded to Aliyun OSS; the local index is also backed up to OSS so it survives container restarts. The S3 backend lives in `core/workspace/files/storage/`.

Downloads all go through `GET /files/{file_id}` (`api/routes/files.py`), with an owner ∪ team permission check via `core/foundation/auth/personal_permissions_iface.py::resolve_artifact_access`; Office files support PDF-converted online preview.

### REST API (`/v1/artifacts`, `api/routes/v1/artifacts.py`)

| Endpoint | Description |
|---|---|
| `GET ""` | File / image listing: filter by `type` (document/image), `source_kind` (user_upload/ai_generated), keyword, `scope` (personal/all incl. team), and personal `folder_id`; paginated |
| `GET /favorites` | Favorited chat sessions (the `ChatSession.favorite` flag, with last-message preview) |
| `POST /{artifact_id}/knowledge-base` | Add an artifact to a knowledge base in one click (background vectorization, see [Knowledge Base](knowledge-base.md)) |
| `DELETE /{artifact_id}` | Soft delete |

The frontend My Space panel lives in `src/frontend/src/components/myspace/` (`MySpacePanel.tsx` file listing + `FavoriteList.tsx` favorites), with state in `stores/mySpaceStore.ts`; personal folders are managed by `api/routes/v1/myspace_folders.py` — see [Projects & My Space](projects-myspace.md).

## Chat sharing

`api/routes/v1/chat_shares.py` provides read-only chat share links:

| Endpoint | Description |
|---|---|
| `POST /v1/chat-shares` | Create a share from a snapshot of chat messages (including plan-card data); expiry `3d` / `15d` / `3m` / `permanent` |
| `GET /v1/chat-shares/{share_id}` | Public read of the shared content (no login required) |
| `GET /v1/chat-shares` | My share records |
| `POST /{share_id}/revoke` / `restore` | Suspend / restore access |
| `DELETE /{share_id}` | Delete the record |

Shared content is a message **snapshot** stored in Redis (three `chat_share:*` key groups), degrading to in-process dicts when Redis is unavailable. The viewer is a standalone lightweight page, `src/frontend/src/SharePreviewApp.tsx` — `main.tsx` renders the share view instead of the main app whenever the URL carries a `?share=<share_id>` parameter. The share-record management page is `src/frontend/src/components/share/ShareRecordsPage.tsx`.

## Chart artifacts

Sandbox plotting scripts or data-analysis skills generate charts. Register the
image with `sandbox_get_artifact`, then deliver it with `pin_to_workspace`.
Model management no longer needs a dedicated chart-generation role.

## How document export lands as artifacts

[Agent skills](agent-skills.md) handle Word, Excel and PPT export. The
officecli-docx / officecli-xlsx / officecli-pptx base skills — plus the scene
layers on top of them (forms, academic papers, dashboards, financial models,
pitch decks) — drive the `officecli` binary pre-installed in the sandbox, while
pdf-editing ships its own PDF engine. Skills generate files in the sandbox and
pin them through the conversation workspace artifact flow. The files appear in
attachments and My Space, and xlsx files remain editable in the data canvas.

## End-to-end example

> User: "Look up the last five years of EV production volume, plot it as a bar chart, then export the analysis as Word."

1. The agent fetches data via search / data tools;
2. generates the chart in the sandbox and registers it with `sandbox_get_artifact` → artifact A (PNG, visible in attachments, previewable in canvas);
3. writes the analysis and uses the officecli-docx skill to produce artifact B (docx);
4. both artifacts are pinned into the workspace with the `meta` event and persisted by `persist_artifacts`, appearing in My Space;
5. the user previews the docx in the canvas, then `POST /v1/chat-shares` creates a 15-day share link to send to a colleague.

## Source map

| Topic | Path |
|---|---|
| Canvas panel / Univer spreadsheet | `src/frontend/src/components/canvas/CanvasPanel.tsx`, `UniverSpreadsheet.tsx`, `src/frontend/src/stores/canvasStore.ts` |
| Artifact REST API | `src/backend/api/routes/v1/artifacts.py` |
| Artifact store (local/OSS) | `src/backend/core/workspace/files/artifacts/store.py` |
| Artifact persistence (workspace gate) | `src/backend/core/workspace/files/artifacts/service.py` |
| File download / preview | `src/backend/api/routes/files.py` |
| Chat share API | `src/backend/api/routes/v1/chat_shares.py` |
| Share frontend | `src/frontend/src/SharePreviewApp.tsx`, `src/frontend/src/components/share/ShareRecordsPage.tsx` |
| Document export skills | `src/backend/extensions/skills/default/officecli-*/`, `src/backend/extensions/skills/default/pdf-editing/` |
| My Space frontend | `src/frontend/src/components/myspace/`, `src/frontend/src/stores/mySpaceStore.ts` |

Further reading: [Sandbox](sandbox.md) · [Projects & My Space](projects-myspace.md) · [Storage](storage.md) · [MCP Tools](mcp-tools.md)
