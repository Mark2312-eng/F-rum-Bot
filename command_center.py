"""Role-aware command directory and permission introspection for ZENTRIX."""
from __future__ import annotations

import os
from html import escape

from aiogram.types import Message

from system_roles import ROLES, get_role

# This directory documents real handlers already wired into the bot. It does not
# grant permissions: every protected handler continues to enforce its own checks.
COMMANDS = {
    "start": ("Открыть главное меню", None),
    "help": ("Общая справка", None),
    "commands": ("Команды, доступные вашей роли", None),
    "roleinfo": ("Информация о системной должности", None),
    "mypermissions": ("Мои системные разрешения", None),
    "commandinfo": ("Справка по конкретной команде", None),
    "profile": ("Профиль форума", None),
    "stats": ("Статистика участника группы", None),
    "report": ("Отправить жалобу", None),
    "vipstatus": ("Статус VIP-подписки", None),
    "vipperks": ("Возможности VIP-уровней", None),
    "vipprofile": ("VIP-карточка", None),
    "events": ("Мероприятия сообщества", None),
    "polls": ("Голосования сообщества", None),
    "contests": ("Конкурсы сообщества", None),
    "myrole": ("Моя системная должность", None),
    "warn": ("Выдать предупреждение", "chat_moderation"),
    "mute": ("Ограничить участника", "chat_moderation"),
    "unmute": ("Снять ограничение", "chat_moderation"),
    "kick": ("Исключить участника", "chat_moderation"),
    "ban": ("Заблокировать участника", "chat_moderation"),
    "unban": ("Снять блокировку", "chat_moderation"),
    "warns": ("Проверить предупреждения", "chat_moderation"),
    "warnhistory": ("История предупреждений", "chat_moderation"),
    "warnlist": ("Список участников с предупреждениями", "chat_moderation"),
    "modstats": ("Статистика модерации", "chat_moderation"),
    "modlog": ("Журнал модерации", "chat_moderation"),
    "reports": ("Очередь жалоб", "reports"),
    "reportclose": ("Закрыть жалобу", "reports"),
    "supportqueue": ("Очередь поддержки", "support"),
    "supportreply": ("Ответить на обращение", "support"),
    "supportclose": ("Закрыть обращение", "support"),
    "staff": ("Состав системной команды", "staff_view"),
    "staffinfo": ("Карточка сотрудника", "staff_view"),
    "stafflog": ("История назначений команды", "staff_view"),
    "setrole": ("Назначить системную должность", "staff_manage"),
    "staffremove": ("Снять системную должность", "staff_manage"),
    "settings": ("Настройки модерации", "settings"),
    "syshealth": ("Техническая диагностика", "technical"),
    "createtest": ("Создать тест", "testing_manage"),
    "testresults": ("Результаты тестирования", "testing_review"),
    "chatinfo": ("Информация о группе", None),
    "rules": ("Правила группы", None),
    "roles": ("Роли группы", None),
    "rolelog": ("История ролей группы", None),
    "cmdperms": ("Пороги команд группы", None),
}

def _owner_id() -> int:
    try:
        return int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    except ValueError:
        return 0

def _role_title(role: str | None) -> str:
    if role == "owner":
        return "Владелец проекта"
    return ROLES.get(role or "", {}).get("title", "Участник сообщества")

def command_is_visible(name: str, role: str | None, chat_priority: int = 0) -> bool:
    item = COMMANDS.get(name)
    if item is None:
        return False
    permission = item[1]
    if permission == "chat_moderation":
        threshold = 40 if name in {"ban", "unban"} else 20
        return chat_priority >= threshold or role == "owner" or (role in ROLES and "moderation" in ROLES[role]["permissions"])
    return permission is None or role == "owner" or (
        role in ROLES and permission in ROLES[role]["permissions"]
    )

def visible_commands(role: str | None, chat_priority: int = 0) -> list[str]:
    return sorted(name for name in COMMANDS if command_is_visible(name, role, chat_priority))

async def commands_command(message: Message) -> None:
    if not message.from_user:
        return
    role = await get_role(message.from_user.id, _owner_id())
    lines = [
        "✦ <b>ZENTRIX — ваши команды</b>",
        f"Должность: <b>{escape(_role_title(role))}</b>",
        "",
    ]
    chat_priority = 0
    if message.chat.type in {"group", "supergroup"}:
        from chat_roles import effective_chat_priority
        chat_priority = await effective_chat_priority(message, _owner_id())
    visible = visible_commands(role, chat_priority)
    for name in visible:
        description = COMMANDS[name][0]
        lines.append(f"/{name} — {escape(description)}")
    lines.extend(["", "Подробная справка: /commandinfo НАЗВАНИЕ"])
    await message.answer("\n".join(lines), parse_mode="HTML")

async def roleinfo_command(message: Message) -> None:
    if not message.from_user:
        return
    owner_id = _owner_id()
    own_role = await get_role(message.from_user.id, owner_id)
    raw = (message.text or "").split(maxsplit=1)
    requested = raw[1].strip().lower().lstrip("@") if len(raw) > 1 else ""
    if not requested or requested in {"me", "я", "моя"}:
        role = own_role
        title = _role_title(role)
        permissions = sorted(ROLES.get(role or "", {}).get("permissions", set()))
        if role == "owner":
            permissions = ["Все системные разрешения"]
        await message.answer(
            f"🎭 <b>{escape(title)}</b>\n"
            f"Ключ: <code>{escape(role or 'registered_user')}</code>\n"
            f"Уровень: <b>{100 if role == 'owner' else ROLES.get(role or '', {}).get('rank', 0)}</b>\n"
            f"Разрешения: <code>{escape(', '.join(permissions) or 'базовые команды')}</code>",
            parse_mode="HTML",
        )
        return
    if requested not in ROLES and requested not in {"owner", "project_owner"}:
        await message.reply("Должность не найдена. Используйте /staffroles для каталога должностей.")
        return
    role = "owner" if requested in {"owner", "project_owner"} else requested
    permissions = sorted(ROLES.get(role, {}).get("permissions", set()))
    await message.answer(
        f"🎭 <b>{escape(_role_title(role))}</b>\n"
        f"Ключ: <code>{escape(role)}</code>\n"
        f"Уровень: <b>{100 if role == 'owner' else ROLES[role]['rank']}</b>\n"
        f"Разрешения: <code>{escape(', '.join(permissions) or 'базовые команды')}</code>",
        parse_mode="HTML",
    )

async def mypermissions_command(message: Message) -> None:
    if not message.from_user:
        return
    role = await get_role(message.from_user.id, _owner_id())
    permissions = sorted(ROLES.get(role or "", {}).get("permissions", set()))
    if role == "owner":
        text = "Владелец проекта имеет все системные разрешения."
    else:
        text = ", ".join(permissions) if permissions else "Дополнительных системных разрешений нет."
    await message.answer(
        f"🔐 <b>Ваши разрешения</b>\nДолжность: <b>{escape(_role_title(role))}</b>\n{escape(text)}",
        parse_mode="HTML",
    )

async def commandinfo_command(message: Message) -> None:
    raw = (message.text or "").split(maxsplit=1)
    if len(raw) != 2:
        await message.reply("Формат: /commandinfo НАЗВАНИЕ")
        return
    name = raw[1].strip().lower().lstrip("/")
    item = COMMANDS.get(name)
    if not item:
        await message.reply("Команда не найдена в справочнике.")
        return
    permission = item[1]
    requirement = "Доступна всем" if permission is None else f"Требуется разрешение: {permission}"
    await message.answer(
        f"ℹ️ <b>/{escape(name)}</b>\n{escape(item[0])}\n{escape(requirement)}",
        parse_mode="HTML",
    )
