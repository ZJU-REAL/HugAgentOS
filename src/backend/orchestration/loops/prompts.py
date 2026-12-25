"""Text an autonomous loop shows its worker and keeps in the workspace, rendered from the ledger."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from orchestration.loops.requirements import GoalSpec


def progress_fraction(ledger: Dict[str, Any]) -> str:
    reqs = ledger["requirements"]
    return f"{sum(1 for r in reqs if r.get('passes'))}/{len(reqs)}"


def render_ledger_view(ledger: Dict[str, Any], *, current_id: str) -> str:
    return "\n".join(
        f"- [{'x' if r.get('passes') else ' '}] {r['id']}: {r['description']}{' ← 本轮' if r['id'] == current_id else ''}"
        for r in ledger["requirements"]
    )


def build_requirement_prompt(
    *,
    objective: str,
    ledger: Dict[str, Any],
    req: Dict[str, Any],
    seq: int,
    handoff: str,
    feedback: str,
    strategy_change: bool,
    in_project: bool,
    steering: Optional[List[str]] = None,
) -> str:
    workspace_note = (
        "\n## 工作区（当前项目文件夹）\n你已绑定到用户在输入框选定的**项目**——站点/前端"
        "工程的真实源码就在这个项目文件夹里。开工先列目录、读相关文件，在**已有源码**上继续改，"
        "**不要**从零重写、也不要把产出写到 /workspace 临时区（那样改动不会落到项目里）。"
        if in_project
        else "\n## 持久工作区\n你的文件保存在沙箱 /workspace，**跨迭代持久**且已是 git 仓库。"
        "开工先 `ls -la /workspace` 并读相关文件，在已有成果上继续，不要从零重写。"
    ) + (
        "\n⚠️ 大文件纪律：超过 3 万字符的文件**禁止整读进上下文**（读了也会被截断，"
        "还白白吃掉预算）。核验/定位一律用统计与抽样命令：`wc -m`、`grep -n/-c`、"
        "`head`/`tail`/`sed -n 'a,bp'`、`officecli read <file> --range`；要改哪段就只读哪段。"
        "被截断的工具结果全文都在 /workspace/.offload/ 里，需要时按路径查。"
    )
    parts = [
        f"# 自主任务（第 {seq} 轮 · 需求 {req['id']} · 总进度 {progress_fraction(ledger)}）",
        f"\n## 总目标\n{objective}",
        "\n## 需求账本（只读，你**无权**修改 feature_list.json）\n"
        + render_ledger_view(ledger, current_id=req["id"]),
        (
            f"\n## 🎯 本轮唯一目标：完成需求 {req['id']}\n{req['description']}\n\n"
            "**只做这一条**。不要提前做别的需求、不要改需求账本——把这一条扎实做到位、"
            "落进真实文件（会有一个独立评审员打开你产出的文件逐条核验，光声称做了没用）。"
            + (
                f"\n本需求还有一条机检命令（driver 会亲自执行，退出码 0 才算数）：\n"
                f"`{req['check_cmd']}`\n完工前自己先跑一遍确认能过。"
                if req.get("check_cmd")
                else ""
            )
        ),
        workspace_note,
    ]
    if steering:
        parts.append(
            "\n## 📣 用户临时指令（最高优先级，本轮必须遵循）\n"
            + "\n".join(f"- {s}" for s in steering)
        )
    if handoff:
        parts.append(f"\n## 上一轮交接（git diff + 摘要）\n{handoff}")
    if feedback:
        parts.append("\n## 评审反馈（评审员亲自看了你上轮的真实产出，务必针对性改进）\n" + feedback)
    if strategy_change:
        parts.append(
            "\n## ⚠️ 停滞告警（自我修正）\n这条需求已连续多轮没通过评审。**不要再沿用同一思路**，"
            "本轮请**换一个根本不同的方法/实现/结构**重做，并简述为什么新思路能突破瓶颈。"
        )
    parts.append(
        "\n## 收尾\n完成后自检产出确已写进项目文件。若本项目是一个站点/前端工程且你改动了它，"
        "**务必调用 publish_site 发布新版**（带上现有 site_id 发新版），否则线上站点不会更新。"
        if in_project
        else "\n## 收尾\n完成后自行用 Bash 快速自检，确认本需求确已扎实落地。只做这一条能扎实完成的部分。"
    )
    return "\n".join(parts)


def build_wrapup_prompt(objective: str, ledger: Dict[str, Any], in_project: bool) -> str:
    done = [r for r in ledger["requirements"] if r.get("passes")]
    undone = [r for r in ledger["requirements"] if not r.get("passes")]
    where = "项目文件夹" if in_project else "/workspace"
    return (
        "# 收尾交付（最后一轮，不再评审）\n"
        f"自主任务到此收尾。总目标：\n{objective}\n\n"
        "## 已完成并通过评审的需求\n"
        + ("\n".join(f"- {r['id']}: {r['description']}" for r in done) or "（无）")
        + "\n\n## 未完成的需求\n"
        + ("\n".join(f"- {r['id']}: {r['description']}" for r in undone) or "（无）")
        + f"\n\n## 你的任务\n1. 检查 {where} 里的现有成果，把**已完成部分**整合成对用户"
        "可直接使用的交付形态（该合并的合并、该注册 artifact 的注册"
        + ("、站点有改动就 publish_site 发新版" if in_project else "")
        + "）。\n2. 用中文给用户写一段简明收尾说明：交付了什么、在哪里取用、"
        "未完成的部分还差什么、建议下一步。**如实说明，不得声称未完成的已完成。**\n"
        "3. 只整合与说明，不要开工做新需求。"
    )


def render_progress(
    goal_spec: GoalSpec, ledger: Dict[str, Any], history: List[Dict[str, Any]]
) -> str:
    lines = [
        f"# 目标\n{goal_spec.objective}\n",
        f"# 需求账本（{progress_fraction(ledger)}）",
        render_ledger_view(ledger, current_id=""),
        "",
        "# 迭代日志",
    ]
    for h in history[-30:]:
        lines.append(
            f"- iter {h['seq']} [{h['requirement_id']}] {h['verdict']} · tools={h['tool_calls']} · {h['reason'][:120]}"
        )
    return "\n".join(lines) + "\n"
