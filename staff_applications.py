"""Telegram staff applications and hierarchy-aware review commands."""

from __future__ import annotations

from html import escape
import logging

from aiogram import Dispatcher
from aiogram.filters import Command
from aiogram.types import Message

from database import database
from staff_role_catalog import ROLE_CATALOG
from system_roles import ROLES, has_permission

LOGGER = logging.getLogger(__name__)


def parse_staff_application(value: str) -> tuple[str, str] | None:
    """Parse ROLE_KEY | application text with strict size bounds."""
    parts = value.split("|", 1)
    if len(parts) != 2:
        return None
    role_key = parts[0].strip().lower()
    body = parts[1].strip()
    if role_key not in ROLE_CATALOG or role_key == "registered_user":
        return None
    if not 30 <= len(body) <= 2000:
        return None
    return role_key, body


async def ensure_staff_applications_schema() -> None:
    await database._require_pool().execute("""
        CREATE TABLE IF NOT EXISTS staff_applications (
            id BIGSERIAL PRIMARY KEY,
            user_id BIGINT NOT NULL,
            requested_role TEXT NOT NULL,
            application_text TEXT NOT NULL CHECK (char_length(application_text) BETWEEN 30 AND 2000),
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'reviewing', 'approved', 'rejected')),
            reviewed_by BIGINT,
            review_note TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            reviewed_at TIMESTAMPTZ
        );
        -- Upgrade installations that already have the legacy applications table.
        -- Existing records receive a valid explanatory placeholder; new applications
        -- always provide their own text explicitly in apply_staff_command().
        ALTER TABLE staff_applications
            ADD COLUMN IF NOT EXISTS application_text TEXT NOT NULL
            DEFAULT 'Заявка перенесена из предыдущей версии формы.';
        CREATE INDEX IF NOT EXISTS staff_applications_pending_idx
            ON staff_applications (created_at DESC) WHERE status = 'pending';
        CREATE UNIQUE INDEX IF NOT EXISTS staff_applications_one_open_per_user_idx
            ON staff_applications (user_id) WHERE status IN ('pending', 'reviewing');
        CREATE INDEX IF NOT EXISTS staff_applications_user_idx
            ON staff_applications (user_id, created_at DESC);
    """)
    # Legacy installations may still contain required columns that the current
    # application form no longer writes. Give those columns safe defaults so
    # inserts using the current schema remain compatible.
    pool = database._require_pool()
    for legacy_column in ("experience", "motivation"):
        has_legacy_column = await pool.fetchval(
            """SELECT EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_schema = current_schema()
                  AND table_name = 'staff_applications'
                  AND column_name = $1
            )""",
            legacy_column,
        )
        if has_legacy_column:
            # The column names come only from the fixed allow-list above.
            await pool.execute(
                f"UPDATE staff_applications SET {legacy_column} = '' WHERE {legacy_column} IS NULL"
            )
            await pool.execute(
                f"ALTER TABLE staff_applications ALTER COLUMN {legacy_column} SET DEFAULT ''"
            )

    # Older schemas enforced a non-empty experience value. The current form
    # stores its text in application_text, so that legacy CHECK rejects valid
    # inserts even when the unused legacy column has a default.
    await pool.execute(
        "ALTER TABLE staff_applications DROP CONSTRAINT IF EXISTS staff_applications_experience_check"
    )


async def apply_staff_command(message: Message) -> None:
    if not message.from_user:
        return
    if message.chat.type != "private":
        await message.reply("Заявки на должность принимаются в личном чате с ботом.")
        return
    parsed = parse_staff_application((message.text or "").partition(" ")[2])
    if parsed is None:
        await message.answer(
            "Формат: <code>/apply КЛЮЧ_ДОЛЖНОСТИ | Почему вы хотите вступить в команду и какой у вас опыт (не менее 30 символов)</code>\n"
            "Список должностей: /staffroles.",
            parse_mode="HTML",
        )
        return
    role_key, body = parsed
    pool = database._require_pool()
    try:
        row = await pool.fetchrow(
            """INSERT INTO staff_applications (user_id, requested_role, application_text)
               VALUES ($1, $2, $3) RETURNING id""",
            message.from_user.id, role_key, body,
        )
    except Exception:
        try:
            pending = await pool.fetchval(
                "SELECT id FROM staff_applications WHERE user_id = $1 AND status IN ('pending', 'reviewing')",
                message.from_user.id,
            )
        except Exception:
            LOGGER.exception("Could not check for an existing staff application")
            await message.answer(
                "⚠️ Не удалось проверить предыдущие заявки. Попробуйте отправить заявку позже."
            )
            return
        if pending:
            await message.answer(f"У вас уже есть заявка #{pending} на рассмотрении.")
            return
        LOGGER.exception("Could not save staff application for user_id=%s", message.from_user.id)
        await message.answer(
            "⚠️ Не удалось сохранить заявку из-за ошибки базы данных. "
            "Ошибка записана в журнал, повторите попытку позже."
        )
        return
    await message.answer(
        f"✅ Заявка <b>#{row['id']}</b> отправлена на рассмотрение.\n"
        f"Желаемая должность: <b>{escape(ROLE_CATALOG[role_key].title)}</b>. "
        "О результате сообщим сюда.",
        parse_mode="HTML",
    )


async def staff_roles_command(message: Message) -> None:
    lines = ["👥 <b>Должности ZENTRIX</b>", "Подать заявку: <code>/apply КЛЮЧ | ТЕКСТ</code>", ""]
    for key, role in ROLE_CATALOG.items():
        if key == "registered_user":
            continue
        lines.append(f"• <code>{escape(key)}</code> — {escape(role.title)}")
    await message.answer("\n".join(lines), parse_mode="HTML")

async def list_staff_applications_command(message: Message, owner_id: int) -> None:
    if message.chat.type != "private":
        await message.reply("Очередь заявок доступна только в личном чате с ботом.")
        return
    if not message.from_user or not await has_permission(message.from_user.id, owner_id, "staff_view"):
        await message.answer("⛔ Просматривать заявки могут сотрудники с правом просмотра состава.")
        return
    rows = await database._require_pool().fetch(
        """SELECT id, user_id, requested_role, application_text, created_at
           FROM staff_applications WHERE status = 'pending'
           ORDER BY created_at ASC LIMIT 5"""
    )
    if not rows:
        await message.answer("📭 Новых заявок нет.")
        return
    lines = ["📨 <b>Заявки на вступление в команду</b>"]
    for row in rows:
        role = ROLE_CATALOG.get(str(row["requested_role"]))
        title = role.title if role else str(row["requested_role"])
        submitted = row["created_at"].strftime("%d.%m.%Y %H:%M UTC")
        lines.append(
            f"\n<b>#{row['id']}</b> · <code>{row['user_id']}</code> · {escape(title)}\n"
            f"{escape(row['application_text'][:220])}\n"
            f"<i>{submitted}</i>\n"
            f"/applicationapprove {row['id']} · /applicationreject {row['id']} причина"
        )
    await message.answer("\n".join(lines), parse_mode="HTML")


async def approve_staff_application_command(message: Message, owner_id: int) -> None:
    if message.chat.type != "private":
        await message.reply("Рассмотрение заявок доступно только в личном чате с ботом.")
        return
    if not message.from_user or not await has_permission(message.from_user.id, owner_id, "staff_manage"):
        await message.answer("⛔ Для одобрения заявок требуется право управления персоналом.")
        return
    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Формат: /applicationapprove ID")
        return
    application_id = int(parts[1])
    pool = database._require_pool()
    row = await pool.fetchrow(
        """UPDATE staff_applications SET status = 'reviewing'
           WHERE id = $1 AND status = 'pending'
           RETURNING user_id, requested_role""",
        application_id,
    )
    if row is None:
        await message.answer("Заявка не найдена или уже рассматривается.")
        return
    role_key = str(row["requested_role"])
    role_ranks = {key: int(data["rank"]) for key, data in ROLES.items()}
    try:
        assigned = await database.assign_system_role_guarded(
            int(row["user_id"]), role_key, message.from_user.id, owner_id, role_ranks
        )
    except Exception:
        await pool.execute(
            "UPDATE staff_applications SET status = 'pending' WHERE id = $1 AND status = 'reviewing'",
            application_id,
        )
        raise
    if not assigned:
        await pool.execute(
            "UPDATE staff_applications SET status = 'pending' WHERE id = $1 AND status = 'reviewing'",
            application_id,
        )
        await message.answer("⛔ Назначение запрещено иерархией должностей. Заявка оставлена в очереди.")
        return
    await pool.execute(
        """UPDATE staff_applications SET status = 'approved', reviewed_by = $2,
           reviewed_at = NOW() WHERE id = $1 AND status = 'reviewing'""",
        application_id, message.from_user.id,
    )
    role_title = ROLE_CATALOG[role_key].title
    await message.answer(
        f"✅ Заявка #{application_id} одобрена. Пользователю назначена должность «{escape(role_title)}»."
    )
    try:
        await message.bot.send_message(
            int(row["user_id"]),
            f"🎉 Ваша заявка #{application_id} одобрена. Вам назначена должность: {role_title}.",
        )
    except Exception:
        pass


async def reject_staff_application_command(message: Message, owner_id: int) -> None:
    if message.chat.type != "private":
        await message.reply("Рассмотрение заявок доступно только в личном чате с ботом.")
        return
    if not message.from_user or not await has_permission(message.from_user.id, owner_id, "staff_manage"):
        await message.answer("⛔ Для отклонения заявок требуется право управления персоналом.")
        return
    parts = (message.text or "").split(maxsplit=2)
    if len(parts) < 2 or not parts[1].isdigit():
        await message.answer("Формат: /applicationreject ID причина")
        return
    application_id = int(parts[1])
    reason = parts[2].strip()[:500] if len(parts) == 3 else "Решение администрации"
    row = await database._require_pool().fetchrow(
        """UPDATE staff_applications SET status = 'rejected', reviewed_by = $2,
           review_note = $3, reviewed_at = NOW()
           WHERE id = $1 AND status = 'pending'
           RETURNING user_id""",
        application_id, message.from_user.id, reason,
    )
    if row is None:
        await message.answer("Заявка не найдена или уже рассматривается.")
        return
    await message.answer(f"Заявка #{application_id} отклонена.")
    try:
        await message.bot.send_message(
            int(row["user_id"]),
            f"Заявка #{application_id} отклонена. Причина: {reason}",
        )
    except Exception:
        pass


def register_staff_application_handlers(dispatcher: Dispatcher, owner_id: int) -> None:
    dispatcher.message.register(apply_staff_command, Command("apply"))
    dispatcher.message.register(staff_roles_command, Command("staffroles"))
    dispatcher.message.register(
        lambda message: list_staff_applications_command(message, owner_id),
        Command("applications"),
    )
    dispatcher.message.register(
        lambda message: approve_staff_application_command(message, owner_id),
        Command("applicationapprove"),
    )
    dispatcher.message.register(
        lambda message: reject_staff_application_command(message, owner_id),
        Command("applicationreject"),
    )
