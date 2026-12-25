import { VOICE_DICT } from './voice';
import { WORKBENCH_AUTH_DICT } from './workbenchAuth';
import { WORKBENCH_DICT } from './workbench';
import { ARCHIVE_DICT } from './archive';
import { PROJECT_ENVIRONMENT_DICT } from "./projectEnvironment";
import { MARKET_VERSIONS_DICT } from './marketVersions';
import { CANVAS_EN } from './canvas';
/** 各域英文字典合并出口。key 为中文原文；重复 key 后者覆盖（应保持译文一致）。 */
import MODEL_REASONING_DICT from './modelReasoning';
import { CORE_DICT } from './core';
import { CHAT_DICT } from './chat';
import { CHAT_FORK_DICT } from './chatFork';
import { SIDE_CHAT_DICT } from './sideChat';
import { HOOKS_DICT } from './hooks';
import { PANELS_DICT } from './panels';
import { TOOL_DICT } from './tool';
import { PLUGIN_UI_DICT } from './pluginUi';
import { CATALOG_DICT } from './catalog';
import { SETTINGS_DICT } from './settings';
import { MYSPACE_DICT } from './myspace';
import { LAB_DICT } from './lab';
import { ADMIN_SKILLS_DICT } from './adminSkills';
import { STORES_DICT } from './stores';
import { APIDOC_DICT } from './apidoc';
import { AGENT_MARKET_DICT } from './agentMarket';
import { ONBOARDING_DICT } from './onboarding';
import { MCP_MARKET_DICT } from './mcpMarket';

import { AGENT_API_DICT } from './agentApi';

import { APPLICATION_HOSTING_DICT } from './applicationHosting';
import { CE_SHARED_DICT } from './ceShared';
import { PERSONAL_AGENT_DICT } from './personalAgent';

import { SIDEBAR_LAYOUT_DICT } from './sidebarLayout';
import { GATEWAY_DICT } from './gateway';
import { WIKI_DICT } from './wiki';
import { COMPONENTS_MISC_DICT } from './componentsMisc';
import { COMPONENTS_REFACTOR_DICT } from './componentsRefactor';
import { FORM_LAYOUT_DICT } from './formLayout';

import { UI_COMMON_DICT } from './uiCommon';
import { UI_FRAME_DICT } from './uiFrame';
import { UI_CHAT_DICT } from './uiChat';
import { UI_CANVAS_DICT } from './uiCanvas';
import { UI_PERSONAL_DICT } from './uiPersonal';
import { UI_WORK_DICT } from './uiWork';
import { UI_SPACE_DICT } from './uiSpace';
import { UI_ABILITY_DICT } from './uiAbility';
import { UI_SETTINGS_DICT } from './uiSettings';

export const EN_DICT: Record<string, string> = {
  ...UI_COMMON_DICT,
  ...UI_FRAME_DICT,
  ...UI_CHAT_DICT,
  ...UI_CANVAS_DICT,
  ...UI_PERSONAL_DICT,
  ...UI_WORK_DICT,
  ...UI_SPACE_DICT,
  ...UI_ABILITY_DICT,
  ...UI_SETTINGS_DICT,
  ...FORM_LAYOUT_DICT,
  ...VOICE_DICT,
  ...WORKBENCH_DICT,
  ...WORKBENCH_AUTH_DICT,
  ...ARCHIVE_DICT,
  ...PROJECT_ENVIRONMENT_DICT,
  ...SIDEBAR_LAYOUT_DICT,
  ...CANVAS_EN,
  ...APPLICATION_HOSTING_DICT,
  ...PERSONAL_AGENT_DICT,
  ...CORE_DICT,
  ...MODEL_REASONING_DICT,
  ...AGENT_API_DICT,
  ...CHAT_DICT,
  ...CHAT_FORK_DICT,
  ...SIDE_CHAT_DICT,
  ...HOOKS_DICT,
  ...PANELS_DICT,
  ...TOOL_DICT,
  ...PLUGIN_UI_DICT,
  ...CATALOG_DICT,
  ...SETTINGS_DICT,
  ...MYSPACE_DICT,
  ...LAB_DICT,
  ...ADMIN_SKILLS_DICT,
  ...MARKET_VERSIONS_DICT,
  ...STORES_DICT,
  ...APIDOC_DICT,
  ...AGENT_MARKET_DICT,
  ...ONBOARDING_DICT,
  ...MCP_MARKET_DICT,
  ...GATEWAY_DICT,
  ...WIKI_DICT,
  ...COMPONENTS_MISC_DICT,
  ...COMPONENTS_REFACTOR_DICT,
  ...CE_SHARED_DICT,
};
