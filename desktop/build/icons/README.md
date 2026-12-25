# 应用图标

`electron-builder.config.cjs` 引用本目录的图标：

- Windows：`icon.ico`（应用、NSIS 安装器与卸载器共用）
- Linux：`icon.png` 及各尺寸 PNG
- macOS：`icon.icns`
- 系统托盘（各平台）：`icon.ico` 与 PNG 随包放到 `resources/icons/`，运行时读取

PNG 与 `icon.ico` 是透明底的品牌标志。macOS 的 `icon.icns` 单独生成：标志放在白色圆角方块上，
按 Apple 1024 网格（824 主体、圆角 185、轻阴影）绘制。macOS 26 会把不符合标准圆角方块形状的旧式图标
放进灰色底板，所以 macOS 图标必须自带白底。

更换品牌时：

1. 用新 logo 生成透明底 PNG 与 `icon.ico`。
2. 重新生成 macOS 图标（需要 Pillow 与 macOS 自带的 iconutil）：

```bash
python3 build/macos/make-icon.py /path/to/logo-1024.png build/icons/icon.icns
```
