"""What an approval card and an IM notice say about a computer action."""
from sqlalchemy import select

from core.foundation.db.models import ChatMessage
from personal_agent.channels import im_actions
from personal_agent.models import PersonalDevice, PersonalMessageTask
from tests.test_personal_agent import personal_agent_on, sessions  # noqa: F401
from tests.test_personal_agent_im_actions import im, im_task, receive, settle_run  # noqa: F401

LONG = "这是一段很长的文字。" * 12  # 120 characters


class Agent:
    user_id = "owner"


def steps_action(target="device:mac1", **extra):
    return {"kind": "computer.steps", "target": target, "generation": 3, "app": "TextEdit", "window": "123:456",
            "snapshot_id": "s0000002a", "steps": [
                {"type": "click", "element": "s0000002a:3"},
                {"type": "type", "element": "s0000002a:5", "text": LONG},
                {"type": "hotkey", "keys": ["cmd", "s"]},
                {"type": "menu", "path": ["文件", "导出…"]},
                {"type": "scroll", "element": "s0000002a:9", "direction": "down", "amount": 3},
                {"type": "open_browser", "url": "https://example.com/a"},
                {"type": "key", "key": "enter"},
                {"type": "click", "x": 40, "y": 80}], **extra}


def add_device(db, user_id="owner", name="办公室 Mac"):
    db.add(PersonalDevice(id="mac1", user_id=user_id, name=name, platform="macos", secret_hash="0"))
    db.commit()


def test_steps_name_the_device_window_and_every_step(sessions):
    with sessions() as db:
        add_device(db)
        line = im_actions.describe(steps_action(), db, Agent())
        lines, body = im_actions.explain(db, Agent(), steps_action(title="未命名"))
    assert line.startswith("在你的电脑「办公室 Mac」的 TextEdit 中执行 8 步操作：1. 点击 元素 #3；2. 输入文字")
    assert lines[:5] == ["操作：电脑操作（共 8 步）", "设备：你的电脑「办公室 Mac」", "应用：TextEdit", "窗口：未命名",
                         "第 1 步：点击 元素 #3"]
    assert lines[5:12] == ["第 2 步：输入文字 元素 #5「" + LONG[:80] + "…」", "第 3 步：按组合键 cmd+s",
                           "第 4 步：选择菜单「文件 > 导出…」", "第 5 步：向下滚动 3 格 元素 #9",
                           "第 6 步：打开网页 https://example.com/a", "第 7 步：按键 enter", "第 8 步：点击 坐标 (40, 80)"]
    # The cut text is shown whole in the body, so the owner reads all of it before approving.
    assert body == "第 2 步输入的全文：\n" + LONG


def test_another_owners_device_is_not_named(sessions):
    with sessions() as db:
        add_device(db, user_id="other", name="别人的电脑")
        assert im_actions.describe(steps_action(), db, Agent()).startswith("在你的电脑的 TextEdit 中")


async def test_im_notice_lists_the_steps(im):  # noqa: F811
    user = await receive(im, "在文本编辑里写一句话", "m1")
    with im.sessions() as db:
        add_device(db)
    task_id = im_task(im, user, pending_approval={"id": "a1", "action": steps_action()})
    with im.sessions() as db:
        settle_run(db, task_id, "等待批准")
        notice = db.scalar(select(ChatMessage).join(PersonalMessageTask, PersonalMessageTask.message_id == ChatMessage.message_id)
                           .where(PersonalMessageTask.relation == "approval"))
    text = notice.content
    assert text.startswith("「") and "需要你批准一项电脑操作。\n操作：电脑操作（共 8 步）\n设备：你的电脑「办公室 Mac」\n应用：TextEdit\n" in text
    assert "第 4 步：选择菜单「文件 > 导出…」\n" in text and "回复「同意」允许这一次" in text


def test_approved_elements_are_named_as_the_read_named_them():
    from personal_agent.computer import steps as step_rules
    labels = step_rules.element_labels('- [0] AXWindow "e2e-note.txt"\n'
                                       '  - [1] AXTextArea = "private draft" [id=First Text View]\n'
                                       '  - [4] AXButton "发送" [actions=[press]]')
    # The current value of a field never becomes its name.
    assert labels == {"0": "窗口「e2e-note.txt」", "1": "文本区「First Text View」", "4": "按钮「发送」"}
    steps = [{"type": "type", "element": "s00000004:1", "text": "hi"}, {"type": "click", "element": "s00000004:4"}]
    action = {"kind": "computer.steps", "target": "cloud", "app": "TextEdit", "window": "1:2",
              "snapshot_id": "s00000004", "steps": steps, "targets": step_rules.targets_of(steps, labels)}
    text = im_actions.describe_computer(action)
    assert "文本区「First Text View」" in text and "按钮「发送」" in text and "元素 #" not in text
    lines, _ = im_actions.explain_computer(None, None, action)
    assert any("按钮「发送」" in line for line in lines)
    # Without names (an approval stored before this), the row number is shown as before.
    assert "元素 #1" in im_actions.describe_computer({**action, "targets": None})
