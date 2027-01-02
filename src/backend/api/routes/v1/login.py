"""Login and registration pages for local accounts.

A successful form POST issues a one-time ticket and redirects to the app, which exchanges the
ticket for a session at ``/v1/auth/ticket/exchange``.
"""

import json
from html import escape
from posixpath import normpath
from typing import Any, Dict, Optional
from urllib.parse import SplitResult, parse_qsl, quote, unquote, urlencode, urlsplit, urlunsplit

from core.foundation.auth.login.tickets import issue_login_ticket
from core.foundation.db.threads import run_db
from core.foundation.infra.logging import get_logger
from core.workspace.site_content.branding import get_branding_info, is_register_allowed
from fastapi import APIRouter, Form, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse

logger = get_logger(__name__)

router = APIRouter(tags=["Auth Login"])

_HOME = SplitResult("", "", "/", "", "")
# First path segments the server answers itself (published sites, files, API) rather than the app.
_SERVER_PATHS = frozenset(
    {
        "api",
        "applications-mcp",
        "docs",
        "files",
        "gateway",
        "login",
        "openapi.json",
        "redoc",
        "register",
        "site",
        "v1",
    }
)

_SVG_ICONS: Dict[str, str] = {
    "shield": '<path d="M12 3l8 4v5c0 5-3.5 8.5-8 9c-4.5-.5-8-4-8-9V7l8-4z"></path>',
    "user": '<path d="M12 12a4.2 4.2 0 1 0 0-8.4a4.2 4.2 0 0 0 0 8.4Z"></path><path d="M4.8 19.2a7.2 7.2 0 0 1 14.4 0"></path>',
    "email": '<rect x="3" y="5" width="18" height="14" rx="2"></rect><path d="M3 7l9 7l9-7"></path>',
    "lock": '<rect x="5.5" y="10.5" width="13" height="9" rx="2"></rect><path d="M8.5 10.5V8.4a3.5 3.5 0 1 1 7 0v2.1"></path>',
    "badge": '<path d="M4 5h16v4H4zM4 11h16v8H4z"></path>',
    "phone": '<path d="M6.6 3h3l1.5 4l-2 1.5a10 10 0 0 0 6.4 6.4l1.5-2l4 1.5v3a2 2 0 0 1-2 2A16 16 0 0 1 4 6.6a2 2 0 0 1 2.6-3.6z"></path>',
}

_REGISTER_FIELD_SPECS = (
    (
        "reg-code",
        "code",
        "text",
        "注册码",
        "请输入注册码",
        "shield",
        "",
        'autocomplete="off" required',
    ),
    (
        "reg-username",
        "username",
        "text",
        "账号",
        "账号（仅英文、数字、下划线，2-32 位）",
        "user",
        " field-user",
        'autocomplete="username" pattern="[A-Za-z0-9_]{2,32}" required',
    ),
    (
        "reg-nickname",
        "nickname",
        "text",
        "用户名",
        "请输入用户名（昵称，最多 32 位）",
        "user",
        " field-user",
        'autocomplete="nickname" maxlength="32" required',
    ),
    (
        "reg-email",
        "email",
        "email",
        "邮箱",
        "请输入邮箱",
        "email",
        "",
        'autocomplete="email" required',
    ),
    (
        "reg-password",
        "password",
        "password",
        "密码",
        "请设置密码（至少 8 位）",
        "lock",
        " field-pass",
        'autocomplete="new-password" required',
    ),
    (
        "reg-confirm",
        "confirm_password",
        "password",
        "确认密码",
        "请再次输入密码",
        "lock",
        " field-pass",
        'autocomplete="new-password" required',
    ),
    (
        "reg-realname",
        "real_name",
        "text",
        "真实姓名",
        "真实姓名（可选）",
        "badge",
        "",
        'autocomplete="name"',
    ),
    (
        "reg-phone",
        "phone",
        "text",
        "联系方式",
        "联系方式（可选）",
        "phone",
        "",
        'autocomplete="tel"',
    ),
)

_I18N_EN: Dict[str, str] = {
    "统一身份认证登录": "Unified Identity Sign-in",
    "AI 问答": "AI Q&A",
    "智能体": "Agents",
    "知识库": "Knowledge Base",
    "登录": "Sign in",
    "注册": "Sign up",
    "注册并登录": "Sign up & Sign in",
    "切换语言": "Switch language",
    "请输入账号或邮箱": "Enter username or email",
    "请输入密码": "Enter password",
    "记住登录状态": "Keep me signed in",
    "请输入注册码": "Enter invite code",
    "请输入邮箱": "Enter email",
    "请再次输入密码": "Confirm password",
    "账号（仅英文、数字、下划线，2-32 位）": "Username (letters, digits, underscore; 2-32 chars)",
    "请输入用户名（昵称，最多 32 位）": "Enter display name (max 32 chars)",
    "请设置密码（至少 8 位）": "Set a password (min 8 chars)",
    "真实姓名（可选）": "Real name (optional)",
    "联系方式（可选）": "Phone (optional)",
    "致力于构建面向未来的组织级AI生产力平台": "Building a future-ready, organization-level AI productivity platform",
    "请输入账号和密码": "Enter your username and password",
    "请填写注册码、账号、用户名、邮箱、密码": "Fill in the invite code, username, display name, email and password",
    "账号只能包含英文、数字、下划线，长度 2-32 位": "Username may only contain letters, digits and underscores (2-32 chars)",
    "用户名长度不能超过 32 位": "Display name must be 32 characters or fewer",
    "请输入正确的邮箱格式": "Enter a valid email address",
    "两次输入的密码不一致": "Passwords do not match",
    "用户名或密码错误，请重试": "Incorrect username or password. Please try again.",
    "注册已关闭": "Registration is closed",
    "注册服务暂不可用": "Registration service is temporarily unavailable",
    "注册失败，请稍后重试": "Registration failed. Please try again later.",
    "注册失败": "Registration failed",
    "账号不能为空": "Username is required",
    "用户名不能为空": "Display name is required",
    "邮箱不能为空": "Email is required",
    "邮箱格式不正确": "Invalid email format",
    "账号已被占用": "Username is already taken",
    "邮箱已被使用": "Email is already in use",
    "注册码无效": "Invalid invite code",
    "注册码已被使用": "Invite code has already been used",
    "账号或密码为空": "Username or password is empty",
    "账号或密码错误": "Incorrect username or password",
    "账号已被禁用": "This account has been disabled",
    "账号待审核": "This account is pending approval",
}

_BASE_CSS = """
    :root { --primary:#126dff; --primary-hover:#3c87ff; --text:#262626; --muted:#808080; --border:#d8dbe2; --danger:#fc5d5d; }
    * { box-sizing:border-box; }
    html, body { height:100%; }
    body { margin:0; font-family:"PingFang SC","Microsoft YaHei","微软雅黑",sans-serif; color:var(--text); background:linear-gradient(128deg, rgba(219,233,255,0.18) 0%, rgba(237,244,255,0.10) 36%, rgba(249,251,255,0.06) 74%, rgba(244,248,255,0.16) 100%), __BACKGROUND_LAYER__ linear-gradient(180deg, #f7fbff 0%, #edf5ff 100%); background-attachment:fixed; }
    .page { position:relative; min-height:100vh; overflow:hidden; }
    .page::before { content:""; position:absolute; inset:0; pointer-events:none; background:radial-gradient(circle at 18% 18%, rgba(18,109,255,0.08) 0, rgba(18,109,255,0) 24%), radial-gradient(circle at 88% 12%, rgba(164,197,255,0.14) 0, rgba(164,197,255,0) 22%); }
    .brand { position:relative; z-index:1; display:flex; align-items:center; padding:46px 56px 0; }
    .brand-link { display:inline-flex; align-items:center; gap:12px; text-decoration:none; color:inherit; border-radius:12px; transition:opacity .18s ease, transform .18s ease; }
    .brand-link:hover { opacity:.9; transform:translateY(-1px); }
    .brand-logo { width:280px; max-width:calc(100vw - 112px); height:auto; display:block; }
    .main { position:relative; z-index:1; display:grid; grid-template-columns:minmax(0,1.08fr) minmax(380px,497px); gap:64px; align-items:center; min-height:calc(100vh - 140px); padding:24px 88px 96px; }
    .visual { position:relative; min-height:640px; }
    .scene-tag { position:absolute; display:inline-flex; align-items:center; justify-content:center; min-width:62px; height:26px; padding:0 12px; background:rgba(255,255,255,0.92); border:1px solid rgba(18,109,255,0.34); border-radius:999px; box-shadow:0 8px 18px rgba(37,99,235,0.08); color:#4c4c4c; font-size:12px; line-height:1; }
    .scene-tag::after { content:""; position:absolute; left:50%; top:100%; width:1px; height:18px; background:linear-gradient(180deg, rgba(18,109,255,0.4) 0%, rgba(18,109,255,0) 100%); transform:translateX(-50%); }
    .tag-ai { top:8.8%; left:17%; } .tag-agent { top:26.8%; left:56%; } .tag-kb { top:64%; left:32%; }
    .panel { display:flex; align-items:center; justify-content:center; }
    .card { width:100%; min-height:516px; padding:78px 40px 40px; background:linear-gradient(180deg, rgba(255,255,255,0.93) 0%, rgba(255,255,255,0.88) 100%); border:1px solid rgba(255,255,255,0.72); border-radius:14px; box-shadow:0 18px 50px rgba(149,171,209,0.18), inset 0 1px 0 rgba(255,255,255,0.65); backdrop-filter:blur(10px); }
    .title { margin:0 0 44px; font-size:28px; line-height:1.2; font-weight:600; text-align:center; color:var(--text); }
    .hint { margin:0 0 22px; color:var(--muted); font-size:14px; text-align:center; }
    form { display:flex; flex-direction:column; gap:18px; }
    .sr-only { position:absolute; width:1px; height:1px; padding:0; margin:-1px; overflow:hidden; clip:rect(0,0,0,0); white-space:nowrap; border:0; }
    .field-shell { position:relative; display:flex; align-items:center; height:46px; overflow:hidden; border:1px solid rgba(18,109,255,0.18); border-radius:8px; background:rgba(255,255,255,0.96); transition:border-color .2s ease, box-shadow .2s ease; }
    .field-shell.username-shell { overflow:visible; }
    .field-shell:focus-within { border-color:var(--primary); box-shadow:0 0 0 2px rgba(18,109,255,0.08); }
    .field-icon { flex:0 0 36px; width:36px; height:100%; display:flex; align-items:center; justify-content:center; color:#c3c7cf; opacity:.96; }
    .field-icon svg { width:18px; height:18px; display:block; stroke:currentColor; fill:none; stroke-width:1.75; stroke-linecap:round; stroke-linejoin:round; }
    .field-user svg { width:19px; height:19px; } .field-pass svg { width:18px; height:18px; }
    input[type=text], input[type=email], input[type=password] { display:block; width:100%; height:100%; padding:0 16px 0 4px; font-size:14px; color:var(--text); border:none; border-radius:0; background:transparent; outline:none; box-shadow:none; }
    .error-row { margin-top:-4px; margin-bottom:4px; color:var(--danger); font-size:13px; line-height:1.5; }
    .error-row[hidden] { display:none; }
    button[type=submit] { display:block; width:100%; height:52px; margin-top:6px; font-size:18px; font-weight:600; letter-spacing:.08em; color:#fff; background:var(--primary); border:none; border-radius:8px; box-shadow:0 14px 24px rgba(18,109,255,0.18); cursor:pointer; transition:background .2s ease, transform .2s ease; }
    button[type=submit]:hover { background:var(--primary-hover); transform:translateY(-1px); }
    .footer { position:absolute; left:50%; bottom:22px; z-index:1; width:min(90vw,720px); color:rgba(92,108,132,0.72); font-size:12px; font-weight:400; line-height:1.8; letter-spacing:.02em; text-align:center; transform:translateX(-50%); transition:color .24s ease, opacity .24s ease, transform .24s ease; cursor:default; }
    .footer::after { content:""; position:absolute; left:50%; bottom:-4px; width:140px; height:1px; background:linear-gradient(90deg, rgba(18,109,255,0) 0%, rgba(18,109,255,0.18) 50%, rgba(18,109,255,0) 100%); opacity:0; transform:translateX(-50%); transition:opacity .24s ease, width .28s ease; pointer-events:none; }
    .footer:hover { color:rgba(63,84,119,0.88); transform:translateX(-50%) translateY(-1px); }
    .footer:hover::after { opacity:1; width:184px; }
    @media (max-width: 960px) {
      .brand { padding:28px 24px 0; } .brand-logo { width:240px; max-width:calc(100vw - 48px); }
      .main { grid-template-columns:1fr; gap:24px; min-height:auto; padding:12px 20px 108px; }
      .visual { display:none; } .card { min-height:unset; padding:40px 22px 28px; }
      .title { margin-bottom:28px; font-size:24px; } .lang-toggle { top:16px; right:16px; }
    }
"""

_LOGIN_EXTRA_CSS = """
    .tabs { display:flex; gap:4px; margin:0 0 24px; padding:4px; background:rgba(18,109,255,0.06); border-radius:10px; }
    .tab-btn { flex:1; display:flex; align-items:center; justify-content:center; height:38px; padding:0 12px; font-size:14px; font-weight:500; color:var(--muted); background:transparent; border:none; border-radius:8px; cursor:pointer; transition:background .2s ease, color .2s ease, box-shadow .2s ease; }
    .tab-btn.active { color:var(--primary); background:#fff; box-shadow:0 2px 6px rgba(18,109,255,0.08); }
    .form-panel { display:none; } .form-panel.active { display:flex; flex-direction:column; }
    .lang-toggle { position:fixed; top:28px; right:32px; z-index:6; display:inline-flex; align-items:center; height:34px; padding:0 16px; background:rgba(255,255,255,0.72); border:1px solid rgba(18,109,255,0.18); border-radius:999px; color:rgba(71,92,128,0.85); font-size:13px; letter-spacing:.02em; cursor:pointer; backdrop-filter:blur(12px); -webkit-backdrop-filter:blur(12px); box-shadow:0 6px 18px rgba(49,77,131,0.08); transition:color .2s ease, border-color .2s ease, background .2s ease, transform .2s ease; }
    .lang-toggle:hover { color:var(--primary); border-color:rgba(18,109,255,0.36); background:rgba(255,255,255,0.94); transform:translateY(-1px); }
"""


def _login_branding() -> Dict[str, str]:
    """Configured branding for the login pages, escaped for HTML, CSS and JS contexts."""
    brand = get_branding_info()
    # Percent-encoding leaves no quote, backslash or angle bracket to end the CSS url('…') or the <style>.
    background = quote(brand["login_background_url"], safe=":/?#[]@!$&()*+,;=%~")
    return {
        "name": escape(brand["product_name"]),
        "name_js": json.dumps(brand["product_name"]).replace("<", "\\u003c"),
        "logo": escape(brand["login_logo_url"]),
        "favicon": escape(brand["favicon_url"]),
        "background_preload": (
            f'<link rel="preload" as="image" href="{background}"/>' if background else ""
        ),
        "background_layer": (
            f"url('{background}') center center / cover no-repeat," if background else ""
        ),
    }


def _app_page(redirect: str) -> SplitResult:
    """The app page to return to; anything else becomes the home page.

    The address carries the login ticket, so only the app's own pages may receive it: never
    another host, and never a same-origin path that serves other people's content.
    """
    try:
        parsed = urlsplit(redirect or "/")
    except ValueError:
        return _HOME
    # Browsers read "//host" and "/\host" as another site.
    path = "/" + parsed.path.lstrip("/\\ ")
    # Judge the path the way nginx routes it: decoded, dot segments and repeated slashes resolved.
    first_segment = normpath(unquote(path)).lstrip("/").partition("/")[0]
    if first_segment in _SERVER_PATHS:
        return _HOME
    return SplitResult("", "", path, parsed.query, parsed.fragment)


def _build_redirect_target(redirect: str, ticket: str) -> str:
    """Where a successful sign-in lands: a page of this site, or of LOGIN_APP_BASE when set."""
    from core.foundation.config.settings import settings as _settings

    page = _app_page(redirect)
    query = dict(parse_qsl(page.query, keep_blank_values=True))
    query["ticket"] = ticket
    query["redirect"] = page.path
    target = urlunsplit(page._replace(query=urlencode(query)))
    # Without a configured address the target stays relative, so the browser keeps the origin it
    # is on. Request headers are not consulted: a caller can set them.
    return f"{_settings.sso.login_app_base.rstrip('/')}{target}"


async def _ticket_redirect(redirect: str, user_info: Dict[str, Any]) -> RedirectResponse:
    ticket = await issue_login_ticket(user_info)
    return RedirectResponse(url=_build_redirect_target(redirect, ticket), status_code=303)


def _render_field(
    field_id: str,
    name: str,
    input_type: str,
    label: str,
    placeholder: str,
    icon_key: str,
    icon_extra_class: str = "",
    extra_attrs: str = "",
    *,
    i18n: bool = True,
) -> str:
    ph_attr = f' data-ph="{placeholder}"' if i18n else ""
    attrs = f" {extra_attrs}" if extra_attrs else ""
    return (
        f'<div><label class="sr-only" for="{field_id}">{label}</label>'
        f'<div class="field-shell">'
        f'<span class="field-icon{icon_extra_class}" aria-hidden="true">'
        f'<svg viewBox="0 0 24 24" aria-hidden="true">{_SVG_ICONS[icon_key]}</svg></span>'
        f'<input type="{input_type}" name="{name}" id="{field_id}" '
        f'placeholder="{placeholder}"{ph_attr}{attrs}/>'
        f"</div></div>"
    )


def _render_error_row(row_id: str, error: str) -> str:
    """The form's error line; ``error`` must already be HTML-escaped."""
    hidden = "" if error else " hidden"
    return f'<div class="error-row" id="{row_id}" role="alert"{hidden}>{error}</div>'


def _render_auth_shell(
    *,
    lang: str,
    title: str,
    brand: Dict[str, str],
    brand_href: str,
    extra_css: str,
    card_body: str,
    script: str,
    page_extra_html: str = "",
    i18n_chrome: bool = False,
) -> str:
    css = _BASE_CSS.replace("__BACKGROUND_LAYER__", brand["background_layer"]) + extra_css
    brand_name = brand["name"]
    tag_attr = lambda text: f' data-i18n="{text}"' if i18n_chrome else ""
    return f"""<!DOCTYPE html>
<html lang="{lang}">
<head>
  <meta charset="UTF-8"/>
  <meta name="viewport" content="width=device-width, initial-scale=1.0"/>
  <title>{title}</title>
  <link rel="icon" href="{brand['favicon']}"/>
  {brand['background_preload']}
  <style>{css}</style>
</head>
<body>
  <div class="page">
    <header class="brand">
      <a class="brand-link" href="{brand_href}">
        <img class="brand-logo" src="{brand['logo']}" alt="{brand_name}" />
      </a>
    </header>
    <main class="main">
      <section class="visual" aria-hidden="true">
        <div class="scene-tag tag-ai"{tag_attr("AI 问答")}>AI 问答</div>
        <div class="scene-tag tag-agent"{tag_attr("智能体")}>智能体</div>
        <div class="scene-tag tag-kb"{tag_attr("知识库")}>知识库</div>
      </section>
      <section class="panel"><div class="card">{card_body}</div></section>
    </main>
    {page_extra_html}
    <footer class="footer"{tag_attr("致力于构建面向未来的组织级AI生产力平台")}>致力于构建面向未来的组织级AI生产力平台</footer>
  </div>
  <script>{script}</script>
</body>
</html>"""


def _render_register_form(redirect: str, error_html: str) -> str:
    """Render the registration form section (reuses the login page CSS)."""
    fields_html = "\n".join(_render_field(*spec) for spec in _REGISTER_FIELD_SPECS)
    return (
        f'<div class="form-panel" id="panel-register">'
        f'<form method="POST" action="register" id="registerForm" novalidate>'
        f'<input type="hidden" name="redirect" value="{redirect}"/>'
        f"{fields_html}{error_html}"
        f'<button type="submit" data-i18n="注册并登录">注册并登录</button>'
        f"</form></div>"
    )


@router.get("/login", summary="统一登录页")
async def login_page(
    request: Request,
    redirect: str = Query("/", description="登录成功后前端跳转路径"),
    error: Optional[str] = Query(None, description="登录失败时的错误提示"),
    tab: Optional[str] = Query(None, description="默认显示的 Tab：login / register"),
    reg_error: Optional[str] = Query(None, description="注册失败时的错误提示"),
):
    """Render the login page: a login tab and, when registration is open, a register tab."""
    try:
        from core.foundation.config.settings import settings as _settings

        local_enabled = bool(_settings.auth.local_enabled)
        default_lang = "en" if _settings.edition.edition == "ce" else "zh-CN"
    except Exception:
        local_enabled, default_lang = True, "zh-CN"

    show_register = local_enabled and await run_db(is_register_allowed)
    register_tab = tab == "register" and show_register
    login_active, register_active = ("", "active") if register_tab else ("active", "")

    redirect, error, reg_error = escape(redirect), escape(error or ""), escape(reg_error or "")
    login_error_html = _render_error_row("loginError", error)
    register_error_html = _render_error_row("registerError", reg_error)
    tabs_html = (
        f'<div class="tabs" role="tablist">'
        f'<button type="button" class="tab-btn {login_active}" data-tab="login" role="tab" data-i18n="登录">登录</button>'
        f'<button type="button" class="tab-btn {register_active}" data-tab="register" data-i18n="注册">注册</button></div>'
        if show_register
        else ""
    )
    register_form_html = (
        _render_register_form(redirect, register_error_html) if show_register else ""
    )
    brand = await run_db(_login_branding)

    login_fields = _render_field(
        "username",
        "username",
        "text",
        "账号",
        "请输入账号或邮箱",
        "user",
        " field-user",
        'autocomplete="username" required',
    ) + _render_field(
        "password",
        "password",
        "password",
        "密码",
        "请输入密码",
        "lock",
        " field-pass",
        'autocomplete="current-password" required',
    )
    card_body = f"""
      <h1 class="title" data-i18n="统一身份认证登录">统一身份认证登录</h1>
      {tabs_html}
      <div class="form-panel {login_active}" id="panel-login">
        <form method="POST" action="login" id="loginForm" novalidate>
          <input type="hidden" name="redirect" value="{redirect}"/>
          {login_fields}{login_error_html}
          <div style="display:flex;align-items:center;margin:2px 0 2px;">
            <label style="display:flex;align-items:center;gap:6px;cursor:pointer;font-size:13px;color:var(--muted);user-select:none;">
              <input type="checkbox" name="remember" id="remember" value="1" checked style="width:15px;height:15px;margin:0;cursor:pointer;accent-color:var(--primary);"/>
              <span data-i18n="记住登录状态">记住登录状态</span>
            </label>
          </div>
          <button type="submit" data-i18n="登录">登录</button>
        </form>
      </div>
      {register_form_html}"""

    i18n_json = json.dumps(_I18N_EN, ensure_ascii=False).replace("<", "\\u003c")
    script = f"""
    (function() {{
      const I18N = {i18n_json};
      const LANG_KEY = 'jx_lang';
      let curLang = (() => {{ try {{ const s = localStorage.getItem(LANG_KEY); return s === 'en' || s === 'zh-CN' ? s : '{default_lang}'; }} catch (e) {{ return '{default_lang}'; }} }})();
      function tr(text) {{
        if (curLang !== 'en') return text;
        if (I18N[text]) return I18N[text];
        let m = text.match(/^密码长度至少 (\\d+) 位$/);
        if (m) return 'Password must be at least ' + m[1] + ' characters';
        m = text.match(/^注册失败：([\\s\\S]*)$/);
        return m ? 'Registration failed: ' + m[1] : text;
      }}
      function applyLang() {{
        document.documentElement.lang = curLang === 'en' ? 'en' : 'zh';
        document.title = {brand['name_js']};
        document.querySelectorAll('[data-i18n]').forEach((el) => {{ el.textContent = tr(el.dataset.i18n); }});
        document.querySelectorAll('input[data-ph]').forEach((el) => {{ el.placeholder = tr(el.dataset.ph); }});
        ['loginError', 'registerError'].forEach((id) => {{ const el = document.getElementById(id); if (el && el.dataset.zh) el.textContent = tr(el.dataset.zh); }});
        const tg = document.getElementById('langToggle');
        if (tg) {{ tg.textContent = curLang === 'en' ? '简体中文' : 'English'; tg.setAttribute('aria-label', tr('切换语言')); }}
      }}
      function showError(el, zh) {{ el.dataset.zh = zh; el.textContent = tr(zh); el.hidden = false; }}
      ['loginError', 'registerError'].forEach((id) => {{ const el = document.getElementById(id); if (el && el.textContent.trim()) el.dataset.zh = el.textContent.trim(); }});
      const langToggle = document.getElementById('langToggle');
      if (langToggle) langToggle.addEventListener('click', () => {{ curLang = curLang === 'en' ? 'zh-CN' : 'en'; try {{ localStorage.setItem(LANG_KEY, curLang); }} catch (e) {{}} applyLang(); }});
      applyLang();

      const tabs = Array.from(document.querySelectorAll('.tab-btn'));
      const panels = {{ login: document.getElementById('panel-login'), register: document.getElementById('panel-register') }};
      tabs.forEach((btn) => btn.addEventListener('click', () => {{
        const name = btn.dataset.tab;
        if (!panels[name]) return;
        tabs.forEach((b) => b.classList.toggle('active', b.dataset.tab === name));
        Object.keys(panels).forEach((k) => {{ if (panels[k]) panels[k].classList.toggle('active', k === name); }});
      }}));

      const loginForm = document.getElementById('loginForm'), loginError = document.getElementById('loginError');
      if (loginForm && loginError) {{
        loginForm.addEventListener('submit', (event) => {{
          if (!loginForm.elements['username'].value.trim() || !loginForm.elements['password'].value.trim()) {{
            event.preventDefault(); showError(loginError, '请输入账号和密码');
          }}
        }});
      }}
      const registerForm = document.getElementById('registerForm'), registerError = document.getElementById('registerError');
      if (registerForm && registerError) {{
        const USERNAME_RE = /^[A-Za-z0-9_]{{2,32}}$/, EMAIL_RE = /^[^\\s@]+@[^\\s@]+\\.[^\\s@]+$/;
        registerForm.addEventListener('submit', (event) => {{
          const f = registerForm.elements;
          const code = f['code'].value.trim(), username = f['username'].value.trim();
          const nickname = (f['nickname']?.value || '').trim(), email = (f['email']?.value || '').trim();
          const password = f['password'].value, confirm = f['confirm_password'].value;
          const err =
            (!code || !username || !nickname || !email || !password) ? '请填写注册码、账号、用户名、邮箱、密码' :
            !USERNAME_RE.test(username) ? '账号只能包含英文、数字、下划线，长度 2-32 位' :
            nickname.length > 32 ? '用户名长度不能超过 32 位' :
            !EMAIL_RE.test(email) ? '请输入正确的邮箱格式' :
            password !== confirm ? '两次输入的密码不一致' : null;
          if (err) {{ event.preventDefault(); showError(registerError, err); }}
        }});
      }}
    }})();"""

    return HTMLResponse(
        content=_render_auth_shell(
            lang="en" if default_lang == "en" else "zh-CN",
            title=brand["name"],
            brand=brand,
            brand_href=f"/login?redirect={redirect}",
            extra_css=_LOGIN_EXTRA_CSS,
            card_body=card_body,
            script=script,
            page_extra_html='<button type="button" class="lang-toggle" id="langToggle" aria-label="切换语言">English</button>',
            i18n_chrome=True,
        )
    )


def _encode_query(value: str) -> str:
    return quote(value or "", safe="")


def _try_local_login(username: str, password: str) -> Optional[Dict[str, Any]]:
    """Try local-account authentication. Returns user_info (password stripped) on success."""
    try:
        from core.foundation.config.settings import settings as _settings

        if not _settings.auth.local_enabled:
            return None
        from core.foundation.auth.accounts.local_users import LocalUserService
        from core.foundation.db.engine import SessionLocal
    except Exception as exc:
        logger.warning("local auth unavailable: %s", exc)
        return None

    with SessionLocal() as db:
        try:
            result = LocalUserService(db).authenticate(username, password)
            return result.user_info if result.ok and result.user_info else None
        except Exception as exc:  # noqa: BLE001
            logger.warning("local auth failed unexpectedly: %s", exc)
            return None


def _audit_local_login(
    request: Request, username: str, *, success: bool, user_id: Optional[str] = None
) -> None:
    """Audit local login success/failure; best-effort — never blocks login."""
    try:
        from core.foundation.db.engine import SessionLocal
        from core.foundation.db.repository import AuditLogRepository

        with SessionLocal() as db:
            AuditLogRepository(db).create(
                {
                    "user_id": user_id,
                    "action": "auth.local_login.success" if success else "auth.local_login.failed",
                    "resource_type": "auth",
                    "details": {"username": (username or "")[:120]},
                    "ip_address": request.client.host if request.client else None,
                    "user_agent": request.headers.get("user-agent"),
                    "status": "success" if success else "failure",
                    "error_code": None if success else 401,
                }
            )
    except Exception:  # noqa: BLE001
        pass


def _login_page_path(request: Request) -> str:
    path = request.url.path or "/login"
    if path.endswith("/register"):
        path = path[: -len("/register")] + "/login"
    return path


def _back_to_login(
    request: Request, redirect: str, message: str, *, error_param: str = "error"
) -> RedirectResponse:
    """Send a failed form POST back to the login page with the message to show."""
    url = f"{_login_page_path(request)}?redirect={_encode_query(redirect)}"
    return RedirectResponse(url=f"{url}&{error_param}={_encode_query(message)}", status_code=303)


def _parse_remember(raw: Optional[str]) -> bool:
    return (raw or "").strip().lower() not in ("", "0", "false", "off", "no")


@router.post("/login", summary="登录提交")
async def login_submit(
    request: Request,
    username: str = Form(""),
    password: Optional[str] = Form(None),
    redirect: str = Form("/"),
    remember: Optional[str] = Form(None),
):
    """提交账号密码登录（表单 POST）：验证本地账号，成功 303 跳回 redirect。"""
    username = (username or "").strip()
    if not username or not password or not password.strip():
        return _back_to_login(request, redirect, "请输入账号和密码")

    remember_flag = _parse_remember(remember)

    local_info = await run_db(_try_local_login, username, password)
    if local_info is not None:
        # The login payload carries a local account's users_shadow.user_id as user_center_id.
        user_id = local_info.get("user_center_id")
        await run_db(_audit_local_login, request, username, success=True, user_id=user_id)
        local_info["remember"] = remember_flag
        return await _ticket_redirect(redirect, local_info)

    await run_db(_audit_local_login, request, username, success=False)
    return _back_to_login(request, redirect, "用户名或密码错误，请重试")


@router.post("/register", summary="注册提交")
async def register_submit(
    request: Request,
    code: str = Form(""),
    username: str = Form(""),
    nickname: str = Form(""),
    email: str = Form(""),
    password: str = Form(""),
    confirm_password: str = Form(""),
    real_name: str = Form(""),
    phone: str = Form(""),
    redirect: str = Form("/"),
):
    """提交本地账号注册（表单 POST）：校验注册码与字段后创建本地账号并直接登录。"""

    def _bounce(msg: str) -> RedirectResponse:
        return _back_to_login(request, redirect, msg, error_param="tab=register&reg_error")

    try:
        from core.foundation.config.settings import settings as _settings

        if not _settings.auth.local_enabled or not await run_db(is_register_allowed):
            return _back_to_login(request, redirect, "注册已关闭")
    except Exception:
        pass

    if password != confirm_password:
        return _bounce("两次输入的密码不一致")

    try:
        from core.foundation.auth.accounts.local_users import LocalUserService, NewAccount
        from core.foundation.db.threads import run_in_session
    except Exception as exc:
        logger.warning("local auth module unavailable: %s", exc)
        return _bounce("注册服务暂不可用")

    try:
        result = await run_in_session(
            lambda db: LocalUserService(db).register(
                code,
                NewAccount(
                    username=username,
                    nickname=nickname,
                    email=email,
                    password=password,
                    real_name=real_name,
                    phone=phone,
                ),
            )
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("register failed: %s", exc)
        return _bounce("注册失败，请稍后重试")

    if not result.ok or not result.user_info:
        return _bounce(result.message or "注册失败")

    return await _ticket_redirect(redirect, result.user_info)
