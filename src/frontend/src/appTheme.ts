/**
 * Ant Design theme tokens aligned with UI design spec — a single shared point for main.tsx (including the CE overlay version).
 * 深浅两套 token 的取值与 styles/variables.css 的 :root / :root[data-theme="dark"] 覆盖块一一对应，两边同步改。
 */
import { theme as antdTheme } from 'antd';
import type { ThemeConfig } from 'antd';

const sharedToken = {
  colorPrimary: '#126DFF',
  colorInfo: '#126DFF',
  borderRadius: 10,
  borderRadiusLG: 12,
  borderRadiusSM: 8,
  controlHeight: 32,
  controlHeightSM: 26,
  controlHeightLG: 40,
  fontFamily: 'var(--font-family)',
  fontSize: 14,
  fontSizeSM: 12,
  fontSizeLG: 16,
  fontWeightStrong: 500,
  boxShadow: 'var(--shadow-floating)',
  boxShadowSecondary: 'var(--shadow-floating)',
  boxShadowTertiary: 'none',
};

// 黑白灰加一个蓝：成功与警告不占颜色，红色只留给失败。
const lightToken = {
  colorSuccess: '#5C5C5C',
  colorWarning: '#5C5C5C',
  colorError: '#D92D20',
  colorText: '#1C1C1C',
  colorTextSecondary: '#5C5C5C',
  colorTextTertiary: '#767676',
  colorTextQuaternary: '#767676',
  colorTextPlaceholder: '#767676',
  colorBorder: '#DEDEDE',
  colorBorderSecondary: '#ECECEC',
  colorBgContainer: '#FFFFFF',
  colorBgLayout: '#FAFAFA',
  colorFillAlter: 'transparent',
  colorLink: '#0F62E6',
};

const darkToken = {
  colorSuccess: '#ACACAC',
  colorWarning: '#ACACAC',
  colorError: '#E5483C',
  colorText: '#EDEDED',
  colorTextSecondary: '#ACACAC',
  colorTextTertiary: '#8A8A8A',
  colorTextQuaternary: '#8A8A8A',
  colorTextPlaceholder: '#8A8A8A',
  colorBorder: '#363636',
  colorBorderSecondary: '#262626',
  colorBgContainer: '#151515',
  colorBgElevated: '#1E1E1E',
  colorBgLayout: '#0E0E0E',
  colorBgSpotlight: '#2A2A2A',
  colorFillAlter: 'transparent',
  colorLink: '#7DB0FF',
};

// 组件级令牌引用 CSS 变量，深浅两档共用；结构上的微调在 styles/antd.css。
const components: ThemeConfig['components'] = {
  Button: {
    borderRadius: 16, borderRadiusSM: 13, borderRadiusLG: 20, paddingInline: 14, paddingInlineSM: 10, fontWeight: 400, contentFontSizeSM: 13,
    primaryShadow: 'none', defaultShadow: 'none', dangerShadow: 'none',
    defaultHoverBg: 'var(--color-fill-hover)', defaultHoverColor: 'var(--color-text)', defaultHoverBorderColor: 'var(--color-control)',
    defaultActiveBg: 'var(--color-fill)', defaultActiveColor: 'var(--color-text)', defaultActiveBorderColor: 'var(--color-control)',
    textHoverBg: 'var(--color-fill-hover)',
  },
  Input: { activeShadow: 'none' },
  InputNumber: { activeShadow: 'none' },
  Select: { optionSelectedBg: 'transparent', optionSelectedFontWeight: 400, optionActiveBg: 'var(--color-fill-hover)', optionHeight: 30, optionPadding: '4px 10px' },
  Segmented: { trackBg: 'var(--color-bg-container)', trackPadding: 1, itemSelectedBg: 'var(--color-fill)', itemHoverBg: 'transparent', itemColor: 'var(--color-text-secondary)', itemSelectedColor: 'var(--color-text)' },
  Table: {
    headerBg: 'transparent', headerColor: 'var(--color-text-tertiary)', headerSplitColor: 'transparent', rowHoverBg: 'var(--color-fill-hover)',
    rowSelectedBg: 'var(--color-fill)', rowSelectedHoverBg: 'var(--color-fill)', cellPaddingBlock: 10, cellPaddingInline: 12, cellPaddingBlockMD: 8, cellPaddingInlineMD: 12, cellPaddingBlockSM: 6, cellPaddingInlineSM: 12,
  },
  Tabs: { inkBarColor: 'var(--color-text)', itemSelectedColor: 'var(--color-text)', itemColor: 'var(--color-text-secondary)', itemHoverColor: 'var(--color-text)', itemActiveColor: 'var(--color-text)' },
  Menu: { itemBg: 'transparent', subMenuItemBg: 'transparent', itemSelectedBg: 'var(--color-fill)', itemSelectedColor: 'var(--color-text)', itemHoverBg: 'var(--color-fill-hover)', itemHeight: 30, itemBorderRadius: 8, activeBarBorderWidth: 0 },
  Modal: { borderRadiusLG: 16, titleFontSize: 16 },
  Checkbox: { borderRadiusSM: 4 },
  Dropdown: { borderRadiusLG: 12, borderRadiusSM: 8, paddingBlock: 4, controlItemBgActive: 'var(--color-fill-hover)', controlItemBgActiveHover: 'var(--color-fill-hover)' },
  Popover: { borderRadiusLG: 12 },
  Card: { borderRadiusLG: 14 },
  Switch: { trackHeight: 20, trackMinWidth: 34, handleSize: 16, handleShadow: 'none' },
  Tag: { borderRadiusSM: 10, defaultBg: 'var(--color-fill-hover)', defaultColor: 'var(--color-text-secondary)' },
  Tree: { nodeSelectedBg: 'var(--color-fill)', nodeHoverBg: 'var(--color-fill-hover)' },
};

// 模块级预建常量：同主题下引用稳定，ConfigProvider 无需重算派生 token。
// 「减弱动画」再乘二：antd 的 motion=false 只把自己的过渡时长归零，不碰 Spin / 按钮
// loading 的转圈——第三方动效交给第三方自己的开关，我们不去枚举人家的类名。
const LIGHT_THEME: ThemeConfig = {
  algorithm: antdTheme.defaultAlgorithm,
  token: { ...sharedToken, ...lightToken },
  components,
};
const DARK_THEME: ThemeConfig = {
  algorithm: antdTheme.darkAlgorithm,
  token: { ...sharedToken, ...darkToken },
  components,
};
const LIGHT_THEME_STILL: ThemeConfig = {
  ...LIGHT_THEME,
  token: { ...LIGHT_THEME.token, motion: false },
};
const DARK_THEME_STILL: ThemeConfig = {
  ...DARK_THEME,
  token: { ...DARK_THEME.token, motion: false },
};

export function getAppTheme(isDark: boolean, reducedMotion = false): ThemeConfig {
  if (isDark) return reducedMotion ? DARK_THEME_STILL : DARK_THEME;
  return reducedMotion ? LIGHT_THEME_STILL : LIGHT_THEME;
}
