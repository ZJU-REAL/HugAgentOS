# 图标与标志

- 界面图标：`import { Zap } from 'lucide-react'`，不传 size，默认 16px、线宽 1.6、跟随文字颜色。图标按钮用 `IconButton`（自带提示和 `aria-label`）。
- 第三方产品标志：`components/ui/BrandLogo`；文件类型图标：`components/ui/FileGlyph`（列表）和交付文件卡片自带的图标。
- 产品标志来自页面配置 `branding.logo_url`，不要写死。`assets/design-v2/logo/` 是标志源文件。
