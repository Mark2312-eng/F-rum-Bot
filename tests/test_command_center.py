from command_center import COMMANDS, command_is_visible, visible_commands


def test_public_commands_are_visible_without_staff_role():
    assert command_is_visible("commands", None)
    assert command_is_visible("report", None)
    assert "commands" in visible_commands(None)


def test_moderation_role_sees_moderation_and_report_tools():
    assert command_is_visible("warn", "chat_moderator")
    assert command_is_visible("reports", "chat_moderator")
    assert not command_is_visible("syshealth", "chat_moderator")


def test_technical_role_does_not_inherit_moderation_permissions():
    assert command_is_visible("syshealth", "developer")
    assert not command_is_visible("warn", "developer")
    assert not command_is_visible("setrole", "developer")


def test_support_role_only_sees_support_scoped_staff_commands():
    assert command_is_visible("supportqueue", "support")
    assert command_is_visible("supportreply", "support")
    assert not command_is_visible("ban", "support")


def test_owner_sees_every_documented_command():
    assert set(visible_commands("owner")) == set(COMMANDS)


def test_group_moderator_sees_chat_moderation_commands_without_global_staff_role():
    assert command_is_visible("warn", None, chat_priority=20)
    assert command_is_visible("ban", None, chat_priority=40)
    assert not command_is_visible("ban", None, chat_priority=20)
    assert not command_is_visible("syshealth", None, chat_priority=100)
