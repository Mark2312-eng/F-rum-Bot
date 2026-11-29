"""Free community contests, promo codes and non-monetary engagement rewards."""
from __future__ import annotations

import os
import secrets
from datetime import datetime, timezone
from html import escape

from aiogram import Dispatcher, F
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from aiogram.exceptions import TelegramBadRequest

from database import database
from vip_stars import TIERS


ACHIEVEMENTS = (
    (100, "Первый шаг", "Получить первые 100 баллов"),
    (500, "Активный участник", "Набрать 500 баллов"),
    (1500, "Постоянный участник", "Набрать 1 500 баллов"),
    (5000, "Легенда сообщества", "Набрать 5 000 баллов"),
)


def parse_contest_input(raw: str):
    """Parse title | ISO-8601 deadline with timezone | winners | prize."""
    parts = [part.strip() for part in raw.split("|", 4)]
    if len(parts) != 5 or not all(parts):
        raise ValueError("Формат: название | 2026-12-20T18:00+03:00 | число победителей | приз | silver/gold/diamond")
    vip_tier = parts[4].lower()
    if vip_tier not in TIERS:
        raise ValueError("Выберите VIP: silver, gold или diamond.")
    try:
        ends_at = datetime.fromisoformat(parts[1])
        winners = int(parts[2])
    except (ValueError, TypeError) as exc:
        raise ValueError("Проверь дату и количество победителей.") from exc
    if ends_at.tzinfo is None or ends_at.utcoffset() is None:
        raise ValueError("У даты должен быть часовой пояс, например +03:00.")
    if ends_at <= datetime.now(timezone.utc):
        raise ValueError("Дата завершения должна быть в будущем.")
    if not 1 <= winners <= 50:
        raise ValueError("Количество победителей должно быть от 1 до 50.")
    if len(parts[0]) > 100 or len(parts[3]) > 300:
        raise ValueError("Название — до 100 символов, описание приза — до 300.")
    return parts[0], ends_at, winners, parts[3], vip_tier


def contest_card(title: str, prize: str, ends_at, winners: int, entries: int, contest_id: int, vip_tier: str | None = None) -> str:
    """Render a polished Telegram-native giveaway card."""
    deadline = ends_at.strftime("%d.%m.%Y · %H:%M UTC%z")
    return (
        "╭━━━━━━━━━━━━━━━━━━╮\n"
        "       🎉 <b>F-RUM GIVEAWAY</b>       \n"
        "╰━━━━━━━━━━━━━━━━━━╯\n\n"
        f"<b>{escape(title)}</b>\n\n"
        "🎁 <b>ПРИЗ</b>\n"
        f"{escape(prize)}\n"
        + (f"💎 <b>VIP НАГРАДА:</b> {escape(TIERS[vip_tier]['name'])} · 30 дней\n\n" if vip_tier in TIERS else "\n")
        + "🏆 <b>ПОБЕДИТЕЛИ</b>\n"
        f"{winners}\n\n"
        "👥 <b>УЧАСТНИКИ</b>\n"
        f"{entries}\n\n"
        "⏳ <b>ОКОНЧАНИЕ</b>\n"
        f"{deadline}\n\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "Участие бесплатное. Один аккаунт — одна заявка.\n"
        "Победители выбираются случайным образом.\n"
        f"<i>Конкурс #{contest_id} · F-rum Bot</i>"
    )


def contest_keyboard(contest_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🎉 УЧАСТВОВАТЬ", callback_data=f"contest:join:{contest_id}")
    ]])


def normalize_promo_code(raw: str) -> str:
    code = raw.strip().upper()
    if not 3 <= len(code) <= 32 or not code.replace("_", "").replace("-", "").isalnum():
        raise ValueError("Код должен содержать 3–32 символа: латинские буквы, цифры, _ или -.")
    return code


async def ensure_community_rewards_schema() -> None:
    pool = database._require_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS community_contests (
                    id BIGSERIAL PRIMARY KEY,
                    chat_id BIGINT NOT NULL,
                    created_by BIGINT NOT NULL,
                    title TEXT NOT NULL CHECK (char_length(title) BETWEEN 1 AND 100),
                    prize TEXT NOT NULL CHECK (char_length(prize) BETWEEN 1 AND 300),
                    ends_at TIMESTAMPTZ NOT NULL,
                    winner_count INTEGER NOT NULL CHECK (winner_count BETWEEN 1 AND 50),
                    status TEXT NOT NULL DEFAULT 'open'
                        CHECK (status IN ('open', 'drawn', 'cancelled')),
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    drawn_at TIMESTAMPTZ
                );
                ALTER TABLE community_contests ADD COLUMN IF NOT EXISTS vip_tier TEXT;
                ALTER TABLE community_contests ADD COLUMN IF NOT EXISTS message_id BIGINT;
                ALTER TABLE community_contests ADD COLUMN IF NOT EXISTS message_deleted_at TIMESTAMPTZ;
                UPDATE community_contests SET vip_tier='silver' WHERE vip_tier IS NULL;
                CREATE INDEX IF NOT EXISTS community_contests_chat_idx
                    ON community_contests (chat_id, status, ends_at);
                CREATE TABLE IF NOT EXISTS community_contest_entries (
                    contest_id BIGINT NOT NULL REFERENCES community_contests(id) ON DELETE CASCADE,
                    user_id BIGINT NOT NULL,
                    display_name TEXT NOT NULL DEFAULT '',
                    joined_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    PRIMARY KEY (contest_id, user_id)
                );
                CREATE TABLE IF NOT EXISTS community_contest_winners (
                    contest_id BIGINT NOT NULL REFERENCES community_contests(id) ON DELETE CASCADE,
                    user_id BIGINT NOT NULL,
                    place INTEGER NOT NULL,
                    selected_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    PRIMARY KEY (contest_id, user_id),
                    UNIQUE (contest_id, place)
                );
                CREATE TABLE IF NOT EXISTS community_points (
                    user_id BIGINT PRIMARY KEY,
                    points BIGINT NOT NULL DEFAULT 0 CHECK (points >= 0),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                CREATE TABLE IF NOT EXISTS community_points_ledger (
                    id BIGSERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL,
                    amount INTEGER NOT NULL,
                    reason TEXT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                CREATE INDEX IF NOT EXISTS community_points_rank_idx
                    ON community_points (points DESC, user_id);
                CREATE TABLE IF NOT EXISTS community_promo_codes (
                    code TEXT PRIMARY KEY,
                    points INTEGER NOT NULL CHECK (points BETWEEN 1 AND 10000),
                    max_uses INTEGER NOT NULL CHECK (max_uses BETWEEN 1 AND 100000),
                    uses INTEGER NOT NULL DEFAULT 0,
                    active BOOLEAN NOT NULL DEFAULT TRUE,
                    created_by BIGINT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                CREATE TABLE IF NOT EXISTS community_promo_redemptions (
                    code TEXT NOT NULL REFERENCES community_promo_codes(code),
                    user_id BIGINT NOT NULL,
                    redeemed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    PRIMARY KEY (code, user_id)
                );
                CREATE TABLE IF NOT EXISTS community_daily_claims (
                    user_id BIGINT NOT NULL,
                    claim_date DATE NOT NULL,
                    points INTEGER NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    PRIMARY KEY (user_id, claim_date)
                );
                CREATE TABLE IF NOT EXISTS community_achievements (
                    user_id BIGINT NOT NULL,
                    achievement_key TEXT NOT NULL,
                    awarded_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    PRIMARY KEY (user_id, achievement_key)
                );
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version TEXT PRIMARY KEY,
                    description TEXT NOT NULL,
                    applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                INSERT INTO schema_migrations (version, description)
                VALUES ('0007_community_contests_rewards',
                        'Free contests, points, promo codes, daily rewards and achievements')
                ON CONFLICT (version) DO NOTHING;
            """)


def _is_owner(user_id: int | None) -> bool:
    try:
        owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0"))
    except ValueError:
        owner_id = 0
    return bool(user_id and owner_id > 0 and user_id == owner_id)


async def _add_points(conn, user_id: int, amount: int, reason: str) -> None:
    await conn.execute("""
        INSERT INTO community_points (user_id, points) VALUES ($1, $2)
        ON CONFLICT (user_id) DO UPDATE
        SET points = community_points.points + EXCLUDED.points, updated_at = NOW()
    """, user_id, amount)
    await conn.execute(
        "INSERT INTO community_points_ledger (user_id, amount, reason) VALUES ($1,$2,$3)",
        user_id, amount, reason[:120],
    )
    points = await conn.fetchval("SELECT points FROM community_points WHERE user_id=$1", user_id)
    for threshold, _title, _description in ACHIEVEMENTS:
        if points >= threshold:
            key = str(threshold)
            await conn.execute("""
                INSERT INTO community_achievements (user_id, achievement_key)
                VALUES ($1,$2) ON CONFLICT DO NOTHING
            """, user_id, key)


async def create_contest_command(message: Message) -> None:
    if not _is_owner(message.from_user.id if message.from_user else None):
        await message.answer("⛔ Создавать конкурсы может только владелец проекта.")
        return
    if message.chat.type == "private":
        await message.answer("Создавай конкурс в той группе, где он должен быть опубликован.")
        return
    try:
        title, ends_at, winners, prize, vip_tier = parse_contest_input((message.text or "").partition(" ")[2])
    except ValueError as exc:
        await message.answer(f"⚠️ {escape(str(exc))}")
        return
    async with database._require_pool().acquire() as conn:
        contest_id = await conn.fetchval("""
            INSERT INTO community_contests
                (chat_id, created_by, title, prize, ends_at, winner_count, vip_tier)
            VALUES ($1,$2,$3,$4,$5,$6,$7) RETURNING id
        """, message.chat.id, message.from_user.id, title, prize, ends_at, winners, vip_tier)
    published = await message.answer(
        contest_card(title, prize, ends_at, winners, 0, contest_id, vip_tier),
        parse_mode="HTML", reply_markup=contest_keyboard(contest_id),
    )
    async with database._require_pool().acquire() as conn:
        await conn.execute(
            "UPDATE community_contests SET message_id=$2 WHERE id=$1",
            contest_id, published.message_id,
        )


async def list_contests_command(message: Message) -> None:
    async with database._require_pool().acquire() as conn:
        rows = await conn.fetch("""
            SELECT c.id,c.title,c.prize,c.ends_at,c.winner_count,c.status,c.vip_tier,
                   COUNT(e.user_id)::int AS entries
            FROM community_contests c
            LEFT JOIN community_contest_entries e ON e.contest_id=c.id
            WHERE c.chat_id=$1 AND c.status <> 'cancelled'
            GROUP BY c.id ORDER BY c.created_at DESC LIMIT 10
        """, message.chat.id)
    if not rows:
        await message.answer("🎉 Конкурсов пока нет.")
        return
    for row in rows:
        state = "идёт" if row["status"] == "open" else "завершён"
        keyboard = None
        if row["status"] == "open" and row["ends_at"] > datetime.now(timezone.utc):
            keyboard = contest_keyboard(int(row["id"]))
        await message.answer(
            contest_card(row["title"], row["prize"], row["ends_at"],
                         int(row["winner_count"]), int(row["entries"]), int(row["id"]), row["vip_tier"])
            + f"\n\n<b>Статус:</b> {state.upper()}",
            parse_mode="HTML", reply_markup=keyboard,
        )


async def contest_join_callback(callback: CallbackQuery) -> None:
    if not callback.data or not callback.from_user:
        return
    try:
        contest_id = int(callback.data.rsplit(":", 1)[1])
    except (ValueError, IndexError):
        await callback.answer("Некорректный конкурс.", show_alert=True)
        return
    async with database._require_pool().acquire() as conn:
        async with conn.transaction():
            contest = await conn.fetchrow(
                "SELECT status,ends_at FROM community_contests WHERE id=$1 FOR UPDATE",
                contest_id,
            )
            if not contest or contest["status"] != "open" or contest["ends_at"] <= datetime.now(timezone.utc):
                await callback.answer("Регистрация на этот конкурс завершена.", show_alert=True)
                return
            inserted = await conn.fetchval("""
                INSERT INTO community_contest_entries (contest_id,user_id,display_name)
                VALUES ($1,$2,$3) ON CONFLICT (contest_id,user_id) DO NOTHING
                RETURNING user_id
            """, contest_id, callback.from_user.id, callback.from_user.full_name[:100])
            entries = await conn.fetchval(
                "SELECT COUNT(*) FROM community_contest_entries WHERE contest_id=$1", contest_id
            )
            contest = await conn.fetchrow(
                "SELECT title,prize,ends_at,winner_count,vip_tier FROM community_contests WHERE id=$1",
                contest_id,
            )
    await callback.answer(
        "Вы зарегистрированы в конкурсе." if inserted else "Вы уже участвуете в этом конкурсе."
    )
    if callback.message and contest:
        try:
            await callback.message.edit_text(
                contest_card(contest["title"], contest["prize"], contest["ends_at"],
                             int(contest["winner_count"]), int(entries), contest_id, contest["vip_tier"]),
                parse_mode="HTML", reply_markup=contest_keyboard(contest_id),
            )
        except Exception:
            pass


async def draw_contest_command(message: Message) -> None:
    if not _is_owner(message.from_user.id if message.from_user else None):
        await message.answer("⛔ Подводить итоги может только владелец проекта.")
        return
    args = (message.text or "").split()
    if len(args) != 2 or not args[1].isdigit():
        await message.answer("Формат: /contestdraw ID")
        return
    contest_id = int(args[1])
    async with database._require_pool().acquire() as conn:
        async with conn.transaction():
            contest = await conn.fetchrow(
                "SELECT * FROM community_contests WHERE id=$1 FOR UPDATE", contest_id
            )
            if not contest or contest["status"] != "open":
                await message.answer("Конкурс не найден или итоги уже подведены.")
                return
            if contest["ends_at"] > datetime.now(timezone.utc):
                await message.answer("Сначала дождитесь даты завершения конкурса.")
                return
            entries = await conn.fetch(
                "SELECT user_id,display_name FROM community_contest_entries WHERE contest_id=$1",
                contest_id,
            )
            if not entries:
                await conn.execute(
                    "UPDATE community_contests SET status='drawn',drawn_at=NOW() WHERE id=$1",
                    contest_id,
                )
                await message.answer("Участников нет. Конкурс закрыт без победителей.")
                return
            winners = secrets.SystemRandom().sample(
                list(entries), min(int(contest["winner_count"]), len(entries))
            )
            for place, winner in enumerate(winners, 1):
                await conn.execute("""
                    INSERT INTO community_contest_winners (contest_id,user_id,place)
                    VALUES ($1,$2,$3)
                """, contest_id, winner["user_id"], place)
                winner_id = int(winner["user_id"])
                await _add_points(conn, winner_id, 100, f"Победа в конкурсе #{contest_id}")
                tier = str(contest["vip_tier"])
                previous = await conn.fetchval(
                    "SELECT expires_at FROM bot_vip_memberships WHERE user_id=$1 FOR UPDATE",
                    winner_id,
                )
                membership = await conn.fetchrow("""
                    INSERT INTO bot_vip_memberships (user_id,tier,expires_at)
                    VALUES ($1,$2,NOW() + INTERVAL '30 days')
                    ON CONFLICT (user_id) DO UPDATE SET
                      tier=EXCLUDED.tier,
                      expires_at=GREATEST(bot_vip_memberships.expires_at,NOW()) + INTERVAL '30 days',
                      updated_at=NOW()
                    RETURNING expires_at
                """, winner_id, tier)
                await conn.execute("""
                    INSERT INTO bot_vip_admin_audit
                      (actor_user_id,target_user_id,action,tier,days,previous_expires_at,new_expires_at)
                    VALUES ($1,$2,'grant',$3,30,$4,$5)
                """, int(contest["created_by"]), winner_id, tier, previous, membership["expires_at"])
            await conn.execute(
                "UPDATE community_contests SET status='drawn',drawn_at=NOW() WHERE id=$1",
                contest_id,
            )
    winner_lines = []
    for place, winner in enumerate(winners, 1):
        winner_id = int(winner["user_id"])
        expiry = await database._require_pool().fetchval(
            "SELECT expires_at FROM bot_vip_memberships WHERE user_id=$1", winner_id
        )
        expiry_text = expiry.strftime("%d.%m.%Y %H:%M UTC") if expiry else "срок не определён"
        try:
            await message.bot.send_message(
                winner_id,
                f"🏆 Вы победили в конкурсе «{contest['title']}»!\n"
                f"{TIERS[str(contest['vip_tier'])]['badge']} Вам выдан "
                f"{TIERS[str(contest['vip_tier'])]['name']} на 30 дней.\n"
                f"Подписка действует до: {expiry_text}.",
            )
            dm_status = " · уведомление отправлено"
        except Exception:
            dm_status = " · не удалось написать в ЛС (откройте чат с ботом)"
        winner_lines.append(
            f"{place}. {escape(winner['display_name'] or str(winner_id))} "
            f"(<code>{winner_id}</code>) — {TIERS[str(contest['vip_tier'])]['name']}{dm_status}"
        )
    await message.answer(
        f"🏆 <b>Итоги конкурса #{contest_id}</b>\n"
        f"<b>{escape(contest['title'])}</b>\n🎁 {escape(contest['prize'])}\n\n"
        + "\n".join(winner_lines)
        + "\n\nVIP автоматически выдан каждому победителю на 30 дней и записан в журнал.",
        parse_mode="HTML",
    )



async def delete_expired_contest_posts(bot, *, batch_size: int = 100) -> int:
    """Delete published giveaway posts after their deadlines; leave draw state untouched."""
    pool = database._require_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch("""
            SELECT id,chat_id,message_id FROM community_contests
            WHERE ends_at <= NOW()
              AND message_id IS NOT NULL
              AND message_deleted_at IS NULL
              AND status <> 'cancelled'
            ORDER BY ends_at ASC
            LIMIT $1
        """, batch_size)
    deleted = 0
    for row in rows:
        try:
            await bot.delete_message(int(row["chat_id"]), int(row["message_id"]))
        except TelegramBadRequest as exc:
            # A missing/expired Telegram message cannot be deleted again.
            if "message to delete not found" not in str(exc).lower():
                raise
        else:
            deleted += 1
        async with pool.acquire() as conn:
            await conn.execute("""
                UPDATE community_contests
                SET message_deleted_at=NOW()
                WHERE id=$1 AND message_deleted_at IS NULL
            """, int(row["id"]))
    return deleted


async def expired_contest_cleanup_loop(bot, *, interval_seconds: int = 30) -> None:
    """Periodically remove expired giveaway posts from their original groups."""
    import asyncio
    import logging

    logger = logging.getLogger(__name__)
    while True:
        try:
            count = await delete_expired_contest_posts(bot)
            if count:
                logger.info("Removed %s expired contest posts", count)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Expired contest cleanup failed")
        await asyncio.sleep(interval_seconds)


async def create_promo_command(message: Message) -> None:
    if not _is_owner(message.from_user.id if message.from_user else None):
        await message.answer("⛔ Создавать промокоды может только владелец.")
        return
    args = (message.text or "").split()
    if len(args) != 4:
        await message.answer("Формат: /promocreate КОД БАЛЛЫ КОЛИЧЕСТВО_АКТИВАЦИЙ")
        return
    try:
        code = normalize_promo_code(args[1])
        points, uses = int(args[2]), int(args[3])
        if not 1 <= points <= 10000 or not 1 <= uses <= 100000:
            raise ValueError
    except ValueError:
        await message.answer("Проверь код, баллы (1–10000) и число активаций (1–100000).")
        return
    async with database._require_pool().acquire() as conn:
        try:
            await conn.execute("""
                INSERT INTO community_promo_codes (code,points,max_uses,created_by)
                VALUES ($1,$2,$3,$4)
            """, code, points, uses, message.from_user.id)
        except Exception:
            await message.answer("Такой промокод уже существует.")
            return
    await message.answer(f"✅ Промокод <code>{escape(code)}</code> создан: {points} баллов, активаций: {uses}.", parse_mode="HTML")


async def redeem_promo_command(message: Message) -> None:
    if not message.from_user:
        return
    args = (message.text or "").split(maxsplit=1)
    if len(args) != 2:
        await message.answer("Формат: /promo КОД")
        return
    try:
        code = normalize_promo_code(args[1])
    except ValueError as exc:
        await message.answer(escape(str(exc)))
        return
    async with database._require_pool().acquire() as conn:
        async with conn.transaction():
            promo = await conn.fetchrow(
                "SELECT points,max_uses,uses,active FROM community_promo_codes WHERE code=$1 FOR UPDATE",
                code,
            )
            if not promo or not promo["active"] or promo["uses"] >= promo["max_uses"]:
                await message.answer("Промокод недействителен или лимит активаций исчерпан.")
                return
            inserted = await conn.fetchval("""
                INSERT INTO community_promo_redemptions (code,user_id)
                VALUES ($1,$2) ON CONFLICT DO NOTHING RETURNING user_id
            """, code, message.from_user.id)
            if not inserted:
                await message.answer("Вы уже активировали этот промокод.")
                return
            await conn.execute("UPDATE community_promo_codes SET uses=uses+1 WHERE code=$1", code)
            await _add_points(conn, message.from_user.id, int(promo["points"]), f"Промокод {code}")
    await message.answer(f"🎁 Начислено {promo['points']} баллов. Посмотреть баланс: /points")


async def daily_command(message: Message) -> None:
    if not message.from_user:
        return
    async with database._require_pool().acquire() as conn:
        async with conn.transaction():
            claimed = await conn.fetchval("""
                INSERT INTO community_daily_claims (user_id,claim_date,points)
                VALUES ($1,(NOW() AT TIME ZONE 'UTC')::date,25)
                ON CONFLICT DO NOTHING RETURNING user_id
            """, message.from_user.id)
            if not claimed:
                await message.answer("🎁 Ежедневная награда уже получена. Попробуйте завтра.")
                return
            await _add_points(conn, message.from_user.id, 25, "Ежедневная награда")
            balance = await conn.fetchval("SELECT points FROM community_points WHERE user_id=$1", message.from_user.id)
    await message.answer(f"🎁 Получено 25 баллов. Баланс: {balance}.")


async def points_command(message: Message) -> None:
    if not message.from_user:
        return
    async with database._require_pool().acquire() as conn:
        balance = await conn.fetchval("SELECT points FROM community_points WHERE user_id=$1", message.from_user.id)
        balance = int(balance or 0)
    await message.answer(f"⭐ Ваш баланс: <b>{balance}</b> баллов.\nБаллы не имеют денежной стоимости и не обмениваются на деньги или Stars.", parse_mode="HTML")


async def leaderboard_command(message: Message) -> None:
    async with database._require_pool().acquire() as conn:
        rows = await conn.fetch("""
            SELECT p.user_id,p.points,COALESCE(a.display_name,'') AS display_name
            FROM community_points p
            LEFT JOIN (SELECT DISTINCT ON (user_id) user_id,display_name
                       FROM community_contest_entries ORDER BY user_id,joined_at DESC) a
              ON a.user_id=p.user_id
            ORDER BY p.points DESC,p.user_id LIMIT 10
        """)
    if not rows:
        await message.answer("🏆 Рейтинг пока пуст.")
        return
    lines = [
        f"{i}. {escape(row['display_name'] or str(row['user_id']))} — {row['points']} баллов"
        for i, row in enumerate(rows, 1)
    ]
    await message.answer("🏆 <b>Рейтинг сообщества</b>\n\n" + "\n".join(lines), parse_mode="HTML")


async def achievements_command(message: Message) -> None:
    if not message.from_user:
        return
    async with database._require_pool().acquire() as conn:
        rows = await conn.fetch(
            "SELECT achievement_key,awarded_at FROM community_achievements WHERE user_id=$1 ORDER BY awarded_at",
            message.from_user.id,
        )
        balance = await conn.fetchval("SELECT points FROM community_points WHERE user_id=$1", message.from_user.id)
    earned = {str(row["achievement_key"]): row["awarded_at"] for row in rows}
    lines = []
    for threshold, title, description in ACHIEVEMENTS:
        marker = "🏅" if str(threshold) in earned else "🔒"
        lines.append(f"{marker} <b>{title}</b> — {description}")
    await message.answer(
        "🏅 <b>Мои достижения</b>\n\n" + "\n".join(lines)
        + f"\n\nБаланс: {int(balance or 0)} баллов.",
        parse_mode="HTML",
    )


def register_community_rewards_handlers(dispatcher: Dispatcher) -> None:
    dispatcher.message.register(create_contest_command, Command("contestcreate"))
    dispatcher.message.register(list_contests_command, Command("contests"))
    dispatcher.message.register(draw_contest_command, Command("contestdraw"))
    dispatcher.message.register(create_promo_command, Command("promocreate"))
    dispatcher.message.register(redeem_promo_command, Command("promo"))
    dispatcher.message.register(daily_command, Command("daily"))
    dispatcher.message.register(points_command, Command("points"))
    dispatcher.message.register(leaderboard_command, Command("leaderboard"))
    dispatcher.message.register(achievements_command, Command("achievements"))
    dispatcher.callback_query.register(contest_join_callback, F.data.startswith("contest:join:"))
