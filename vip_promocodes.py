"""Owner-managed promo codes that grant temporary VIP subscriptions."""

from __future__ import annotations

import os
import re
from html import escape

from aiogram import Dispatcher, F
from aiogram.filters import Command
from aiogram.types import Message

from database import database
from vip_stars import TIERS

_CODE_RE = re.compile(r"^[A-Z0-9_-]{4,32}$")
_MAX_DAYS = 3650
_MAX_USES = 100000


def normalize_vip_promo_code(raw: str) -> str:
    code = raw.strip().upper()
    if not _CODE_RE.fullmatch(code):
        raise ValueError("Код должен содержать 4–32 символа: латинские буквы, цифры, _ или -.")
    return code


def parse_vip_promo_create(value: str) -> tuple[str, str, int, int, int]:
    """Parse CODE TIER SUBSCRIPTION_DAYS MAX_USES [CODE_VALIDITY_DAYS]."""
    parts = value.split()
    if len(parts) not in {4, 5}:
        raise ValueError("Формат: КОД silver|gold|diamond ДНИ_VIP ЛИМИТ [СРОК_КОДА_В_ДНЯХ].")
    code = normalize_vip_promo_code(parts[0])
    tier = parts[1].lower()
    if tier not in TIERS:
        raise ValueError("Уровень должен быть silver, gold или diamond.")
    if not parts[2].isdigit() or not parts[3].isdigit():
        raise ValueError("Длительность VIP и лимит активаций должны быть числами.")
    days, max_uses = int(parts[2]), int(parts[3])
    validity_days = 0
    if len(parts) == 5:
        if not parts[4].isdigit():
            raise ValueError("Срок действия кода должен быть числом дней.")
        validity_days = int(parts[4])
    if not 1 <= days <= _MAX_DAYS:
        raise ValueError("Длительность VIP должна быть от 1 до 3650 дней.")
    if not 1 <= max_uses <= _MAX_USES:
        raise ValueError("Лимит активаций должен быть от 1 до 100000.")
    if validity_days < 0 or validity_days > _MAX_DAYS:
        raise ValueError("Срок действия кода должен быть от 1 до 3650 дней или 0 без срока.")
    return code, tier, days, max_uses, validity_days


def _owner_private(message: Message) -> bool:
    try:
        owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    except ValueError:
        owner_id = 0
    return bool(
        message.from_user
        and message.chat.type == "private"
        and owner_id > 0
        and message.from_user.id == owner_id
    )


async def ensure_vip_promocode_schema() -> None:
    pool = database._require_pool()
    await pool.execute("""
        CREATE TABLE IF NOT EXISTS bot_vip_promo_codes (
            code TEXT PRIMARY KEY,
            tier TEXT NOT NULL CHECK (tier IN ('silver', 'gold', 'diamond')),
            duration_days INTEGER NOT NULL CHECK (duration_days BETWEEN 1 AND 3650),
            max_uses INTEGER NOT NULL CHECK (max_uses BETWEEN 1 AND 100000),
            uses INTEGER NOT NULL DEFAULT 0 CHECK (uses >= 0),
            expires_at TIMESTAMPTZ,
            active BOOLEAN NOT NULL DEFAULT TRUE,
            created_by BIGINT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE TABLE IF NOT EXISTS bot_vip_promo_redemptions (
            code TEXT NOT NULL REFERENCES bot_vip_promo_codes(code) ON DELETE CASCADE,
            user_id BIGINT NOT NULL,
            redeemed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (code, user_id)
        );
        CREATE INDEX IF NOT EXISTS bot_vip_promo_codes_active_idx
            ON bot_vip_promo_codes (active, expires_at);
    """)


async def create_vip_promo_command(message: Message) -> None:
    if not _owner_private(message):
        await message.answer("⛔ Создание VIP-промокодов доступно владельцу в личном чате.")
        return
    raw = (message.text or "").partition(" ")[2]
    try:
        code, tier, days, max_uses, validity_days = parse_vip_promo_create(raw)
    except ValueError as exc:
        await message.answer(
            f"Формат: <code>/vipcodecreate КОД silver|gold|diamond ДНИ_VIP ЛИМИТ [СРОК_КОДА]</code>\n{escape(str(exc))}",
            parse_mode="HTML",
        )
        return
    pool = database._require_pool()
    try:
        await pool.execute(
            """INSERT INTO bot_vip_promo_codes
               (code, tier, duration_days, max_uses, expires_at, created_by)
               VALUES ($1, $2, $3, $4,
                       CASE WHEN $5::integer = 0 THEN NULL ELSE NOW() + ($5::integer * INTERVAL '1 day') END,
                       $6)""",
            code, tier, days, max_uses, validity_days, message.from_user.id,
        )
    except Exception:
        await message.answer("Такой VIP-промокод уже существует или не удалось сохранить его.")
        return
    validity = "без срока окончания" if validity_days == 0 else f"{validity_days} дн."
    await message.answer(
        f"✅ VIP-промокод <code>{escape(code)}</code> создан.\n"
        f"Уровень: <b>{TIERS[tier]['name']}</b>\n"
        f"Подписка: <b>{days} дн.</b> · Активаций: <b>{max_uses}</b>\n"
        f"Сам код действует: <b>{validity}</b>.",
        parse_mode="HTML",
    )


async def redeem_vip_promo_command(message: Message) -> None:
    if not message.from_user:
        return
    if message.chat.type != "private":
        await message.reply("Активируйте VIP-промокод в личном чате с ботом: /vipcode КОД.")
        return
    raw = (message.text or "").partition(" ")[2].strip()
    try:
        code = normalize_vip_promo_code(raw)
    except ValueError as exc:
        await message.answer(escape(str(exc)), parse_mode="HTML")
        return

    pool = database._require_pool()
    async with pool.acquire() as connection:
        async with connection.transaction():
            promo = await connection.fetchrow(
                """SELECT tier, duration_days, max_uses, uses, active, expires_at
                   FROM bot_vip_promo_codes WHERE code = $1 FOR UPDATE""",
                code,
            )
            if (
                promo is None
                or not promo["active"]
                or promo["uses"] >= promo["max_uses"]
                or (promo["expires_at"] is not None and promo["expires_at"] <= await connection.fetchval("SELECT NOW()"))
            ):
                await message.answer("Промокод недействителен, отключён или срок его действия закончился.")
                return
            inserted = await connection.fetchval(
                """INSERT INTO bot_vip_promo_redemptions (code, user_id)
                   VALUES ($1, $2) ON CONFLICT DO NOTHING RETURNING user_id""",
                code, message.from_user.id,
            )
            if inserted is None:
                await message.answer("Вы уже активировали этот промокод.")
                return
            tier = str(promo["tier"])
            duration = int(promo["duration_days"])
            await connection.execute(
                """INSERT INTO bot_vip_memberships (user_id, tier, expires_at)
                   VALUES ($1, $2, NOW() + ($3 * INTERVAL '1 day'))
                   ON CONFLICT (user_id) DO UPDATE SET
                     tier = CASE
                       WHEN bot_vip_memberships.expires_at > NOW()
                        AND CASE bot_vip_memberships.tier
                              WHEN 'silver' THEN 1 WHEN 'gold' THEN 2 WHEN 'diamond' THEN 3 ELSE 0 END
                            > CASE EXCLUDED.tier
                              WHEN 'silver' THEN 1 WHEN 'gold' THEN 2 WHEN 'diamond' THEN 3 ELSE 0 END
                       THEN bot_vip_memberships.tier ELSE EXCLUDED.tier END,
                     expires_at = GREATEST(bot_vip_memberships.expires_at, NOW())
                                  + ($3::integer * INTERVAL '1 day'),
                     updated_at = NOW()""",
                message.from_user.id, tier, duration,
            )
            await connection.execute(
                "UPDATE bot_vip_promo_codes SET uses = uses + 1 WHERE code = $1",
                code,
            )

    membership = await pool.fetchrow(
        "SELECT tier, expires_at FROM bot_vip_memberships WHERE user_id = $1",
        message.from_user.id,
    )
    expiry = membership["expires_at"].strftime("%d.%m.%Y %H:%M UTC")
    active_tier = TIERS[str(membership["tier"])]
    await message.answer(
        f"🎉 Промокод активирован!\n"
        f"Ваш VIP: {active_tier['badge']} <b>{active_tier['name']}</b>\n"
        f"Добавлено: <b>{duration} дней</b>\n"
        f"Действует до: <b>{expiry}</b>\n"
        "Проверить статус: /vipstatus",
        parse_mode="HTML",
    )


async def list_vip_promos_command(message: Message) -> None:
    if not _owner_private(message):
        await message.answer("⛔ Просмотр VIP-промокодов доступен только владельцу.")
        return
    rows = await database._require_pool().fetch(
        """SELECT code, tier, duration_days, max_uses, uses, expires_at, active,
                  (expires_at IS NULL OR expires_at > NOW()) AS within_validity
           FROM bot_vip_promo_codes ORDER BY created_at DESC LIMIT 30"""
    )
    if not rows:
        await message.answer("VIP-промокодов пока нет.")
        return
    lines = ["🎟 <b>VIP-промокоды</b>"]
    for row in rows:
        expiry = row["expires_at"].strftime("%d.%m.%Y") if row["expires_at"] else "без срока"
        state = "активен" if row["active"] and row["uses"] < row["max_uses"] and row["within_validity"] else "неактивен"
        lines.append(
            f"• <code>{escape(row['code'])}</code> — {TIERS[str(row['tier'])]['name']}, "
            f"{row['duration_days']} дн., {row['uses']}/{row['max_uses']}, до {expiry} · {state}"
        )
    await message.answer("\n".join(lines), parse_mode="HTML")


async def disable_vip_promo_command(message: Message) -> None:
    if not _owner_private(message):
        await message.answer("⛔ Отключать VIP-промокоды может только владелец.")
        return
    raw = (message.text or "").partition(" ")[2].strip()
    try:
        code = normalize_vip_promo_code(raw)
    except ValueError as exc:
        await message.answer(f"Формат: /vipcodedisable КОД\n{escape(str(exc))}")
        return
    result = await database._require_pool().execute(
        "UPDATE bot_vip_promo_codes SET active = FALSE WHERE code = $1 AND active = TRUE",
        code,
    )
    await message.answer("✅ Промокод отключён." if result.endswith(" 1") else "Активный промокод не найден.")


def register_vip_promocode_handlers(dispatcher: Dispatcher) -> None:
    dispatcher.message.register(create_vip_promo_command, Command("vipcodecreate"))
    dispatcher.message.register(redeem_vip_promo_command, Command("vipcode"))
    dispatcher.message.register(list_vip_promos_command, Command("vipcodes"))
    dispatcher.message.register(disable_vip_promo_command, Command("vipcodedisable"))
