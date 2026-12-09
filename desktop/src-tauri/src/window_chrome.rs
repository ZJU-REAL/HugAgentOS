//! Platform window chrome, shared frontend surfaces, menus and safe areas.
use super::brand;

// ── 一体化桌面标题栏 ───────────────────────────────────────────────────────
//
// 主窗口关闭系统 decorations。Windows/Linux：壳注入第一行 32px 窗口内菜单（文件/编辑/
// 视图/帮助）和最小化/最大化/关闭；macOS：菜单在系统菜单栏，窗口里只有红绿灯。
// 两个平台的第二行（Mac 与红绿灯同一行）由 SPA 自己画：标志或红绿灯留位、侧栏开关、
// 后退、前进、搜索，右侧接对话标题和操作（见 components/desktop/titlebar）。SPA 画了
// 这一行就在 <html> 上标 data-desktop-titlebar，Mac 壳据此收起自己的拖动条；旧版 SPA
// 不标，仍按 28px 拖动条让位。`--hugagent-desktop-titlebar-height` 始终是壳自己占掉的顶部高度。
// 空白处拖动窗口、双击最大化见 drag.js。壳动作走导航哨兵，由 lib.rs 拦截执行，
// 不依赖远程源下不稳定的 Tauri IPC。

const OVERLAY_OFFSET: &str = ".ant-message{top:calc(var(--hugagent-desktop-titlebar-height) + 8px)!important}.ant-notification-top,.ant-notification-topLeft,.ant-notification-topRight{top:calc(var(--hugagent-desktop-titlebar-height) + 24px)!important}";

const TITLEBAR_HEIGHT: u8 = 32;
const TB_OFFSET_SPA: &str =
    ":root{--hugagent-desktop-titlebar-height:32px}body{box-sizing:border-box!important;padding-top:0!important}";
const TB_OFFSET_PAGE: &str =
    ":root{--hugagent-desktop-titlebar-height:32px}body{box-sizing:border-box!important;padding-top:32px!important}";

// Tao's traffic-light y inset (windows.rs) controls the native titlebar container
// height; the 21px inset centres the lights in the 40px title row.
const MAC_TITLEBAR_HEIGHT: u8 = 40;
// An SPA that draws its own title row marks <html data-desktop-titlebar>; older
// SPAs still get the 28px drag strip they were laid out for.
const MAC_OFFSET_SPA: &str =
    ":root{--hugagent-desktop-titlebar-height:28px}:root[data-desktop-titlebar]{--hugagent-desktop-titlebar-height:0px}body{box-sizing:border-box!important;padding-top:0!important}";
const MAC_OFFSET_PAGE: &str =
    ":root{--hugagent-desktop-titlebar-height:40px}body{box-sizing:border-box!important;padding-top:40px!important}";

// 这条标题栏是**注进 SPA 自己那份文档**的（见 inject_after_body），所以 `<html>` 上的
// data-theme 对它同样生效，直接引用应用令牌即可两档自动跟随 —— 不需要再写一套深色覆盖，
// 也不需要 prefers-color-scheme（那会和手动 light/dark/system 三档打架）。
const TB_CSS: &str = include_str!("../../shared/chrome/menu.css");

const TB_MENU: &str = include_str!("../../shared/chrome/menu.html");

const TB_CONTROLS: &str = include_str!("../../shared/chrome/controls.html");

const TB_JS: &str = include_str!("../../shared/chrome/menu.js");

// macOS keeps application actions in the native system menu (menu.rs).
const MAC_TB_CSS: &str = include_str!("../../shared/chrome/mac.css");

const MAC_TB_JS: &str = include_str!("../../shared/chrome/mac.js");

const DRAG_JS: &str = include_str!("../../shared/chrome/drag.js");

/// 仅交付混合模式的包没有别的运行形态可切，菜单里不摆一个点了也没意义的入口。
fn titlebar_menu_for(hybrid_only: bool) -> String {
    if !hybrid_only {
        return TB_MENU.to_string();
    }
    TB_MENU
        .lines()
        .filter(|line| {
            !["run_mode", "server_config", "local_server"]
                .iter()
                .any(|action| line.contains(&format!("data-act=\"{action}\"")))
        })
        .collect::<Vec<_>>()
        .join("\n")
}

fn titlebar_block(offset_css: &str) -> String {
    format!(
        "<style id=\"hugagent-titlebar-style\">{css}{offset}{OVERLAY_OFFSET}</style>\
<header id=\"hugagent-titlebar\" data-height=\"{height}\">{menu}<div class=\"tb-spacer\"></div>{controls}</header>\
<script>{script}{DRAG_JS}</script>",
        css = format!("{TB_CSS}{}", if offset_css == TB_OFFSET_SPA { SPA_CSS } else { "" }),
        offset = offset_css,
        height = TITLEBAR_HEIGHT,
        menu = titlebar_menu_for(brand::HYBRID_ONLY),
        controls = TB_CONTROLS,
        script = TB_JS,
    )
}

fn mac_titlebar_block(offset_css: &str) -> String {
    format!(
        "<style id=\"hugagent-titlebar-style\">{css}{offset}{OVERLAY_OFFSET}</style>\
<header id=\"hugagent-mac-titlebar\" data-height=\"{height}\" aria-hidden=\"true\"></header><script>{script}{DRAG_JS}</script>",
        css = format!("{MAC_TB_CSS}{}", if offset_css == MAC_OFFSET_SPA { SPA_CSS } else { "" }),
        offset = offset_css,
        height = MAC_TITLEBAR_HEIGHT,
        script = MAC_TB_JS,
    )
}

pub(super) fn platform_titlebar_block(spa: bool) -> String {
    if cfg!(target_os = "macos") {
        mac_titlebar_block(if spa { MAC_OFFSET_SPA } else { MAC_OFFSET_PAGE })
    } else {
        titlebar_block(if spa { TB_OFFSET_SPA } else { TB_OFFSET_PAGE })
    }
}

const SPA_CSS: &str = include_str!("../../shared/chrome/workspace.css");

#[cfg(test)]
#[path = "window_chrome_tests.rs"]
mod tests;
