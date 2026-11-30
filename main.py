"""ZENTRIX Telegram moderation and community management bot."""

import asyncio
import hashlib
import hmac
import json
import logging
import os
import time
from datetime import datetime, timezone
from html import escape
from urllib.parse import parse_qsl, urljoin, urlsplit

import aiohttp
import asyncpg
from aiogram import Bot, Dispatcher, F
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import BotCommand, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message, WebAppInfo
from aiohttp import web
from dotenv import load_dotenv

from database import database
from moderation import ban_member, clear_warnings, kick_member, moderate_message, mute_member, owner_summary, purge_messages, register_group, show_ban_info, show_ban_list, show_moderation_log, show_moderation_stats, show_warning_history, show_warning_list, show_warnings, unban_member, unmute_member, warn_member
from group_settings import apply_setting_callback, show_group_settings
from raid_protection import handle_new_members
from advanced_moderation import blacklist_command, nickname_command, report_command, reportclose_command, reports_command, role_command
from system_roles import staff_command, myrole_command, staffinfo_command, setrole_command, staffremove_command, stafflog_command, rolehelp_command, syshealth_command, reporthelp_command, has_permission
from command_center import commands_command, roleinfo_command, mypermissions_command, commandinfo_command
from testing import create_test_command, add_question_command, send_test_command, test_results_command, handle_test_start, test_answer_callback
from chat_roles import roles_command, newrole_command, delrole_command, set_chat_role_command, remove_chat_role_command, editcmd_command, gm_command, rolelog_command, command_permissions_command
from user_stats import ChatActivityMiddleware, user_stats_command
from group_info import admins_command, chatinfo_command, rules_command, setrules_command
from support_system import ensure_support_schema, register_support_routes, register_support_bot
from community_content import ensure_community_content_schema, register_content_routes
from privacy_broadcast import ensure_privacy_schema, has_consent, has_subscription_choice, show_consent_prompt, show_subscription_prompt, register_privacy_broadcast_handlers
from vip_stars import TIERS, ensure_vip_schema, register_vip_handlers, tier_price
from vip_admin import ensure_vip_admin_schema, register_vip_admin_handlers
from vip_promocodes import ensure_vip_promocode_schema, register_vip_promocode_handlers
from staff_applications import ensure_staff_applications_schema, register_staff_application_handlers
from community_events import ensure_events_schema, register_events_poll_handlers
from community_rewards import ensure_community_rewards_schema, expired_contest_cleanup_loop, register_community_rewards_handlers
from community_owner import register_community_owner_handlers
from panel_security import SlidingWindowLimiter, TelegramLoginReplayGuard
from private_message_cleanup import PrivateChatMessageCleanup
from staff_role_catalog import DEPARTMENT_TITLES, ROLE_CATALOG
from system_roles import ROLES as SYSTEM_ROLE_DEFINITIONS

load_dotenv()

LOGGER = logging.getLogger(__name__)
DEFAULT_PORT = 10000
REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=15, connect=5, sock_read=10)
PENDING_INPUTS: dict[tuple[int, int], tuple[str, float]] = {}
PENDING_INPUT_TTL_SECONDS = 300
PANEL_LOGIN_IP_LIMITER = SlidingWindowLimiter()
PANEL_LOGIN_USER_LIMITER = SlidingWindowLimiter()
PANEL_LOGIN_REPLAY_GUARD = TelegramLoginReplayGuard()
PANEL_LOGIN_WINDOW_SECONDS = 600


def set_pending_input(chat_id: int, user_id: int, action: str) -> None:
    """Store a one-time input request scoped to its chat and user."""
    now = time.monotonic()
    expired = [
        key for key, (_action, expires_at) in PENDING_INPUTS.items()
        if expires_at <= now
    ]
    for key in expired:
        PENDING_INPUTS.pop(key, None)
    PENDING_INPUTS[(chat_id, user_id)] = (
        action,
        now + PENDING_INPUT_TTL_SECONDS,
    )


def pop_pending_input(chat_id: int, user_id: int) -> str | None:
    """Consume a pending input once, rejecting expired or cross-chat state."""
    pending = PENDING_INPUTS.pop((chat_id, user_id), None)
    if pending is None:
        return None
    action, expires_at = pending
    return action if expires_at > time.monotonic() else None


def has_pending_input(chat_id: int, user_id: int) -> bool:
    """Check whether this user has an unexpired request in this chat."""
    pending = PENDING_INPUTS.get((chat_id, user_id))
    if pending is None:
        return False
    if pending[1] <= time.monotonic():
        PENDING_INPUTS.pop((chat_id, user_id), None)
        return False
    return True


POLLING_ADVISORY_LOCK_ID = 741_852_963_147
POLLING_LOCK_RETRY_SECONDS = 5


async def acquire_telegram_polling_lock() -> asyncpg.Connection:
    """Hold a PostgreSQL session lock for the entire Telegram polling lifetime.

    A dedicated connection is used so normal application queries cannot release
    the session-level advisory lock by returning a pooled connection.
    """
    database_url = os.getenv("DATABASE_URL", "").strip()
    if not database_url:
        raise RuntimeError("DATABASE_URL is required for the Telegram polling lock")

    while True:
        connection: asyncpg.Connection | None = None
        try:
            connection = await asyncpg.connect(
                dsn=database_url,
                ssl="require",
                timeout=10,
                command_timeout=10,
            )
            acquired = await connection.fetchval(
                "SELECT pg_try_advisory_lock($1)", POLLING_ADVISORY_LOCK_ID
            )
            if acquired:
                LOGGER.info("Telegram polling advisory lock acquired")
                return connection
            LOGGER.warning(
                "Telegram polling is already owned by another instance; retrying in %s seconds",
                POLLING_LOCK_RETRY_SECONDS,
            )
        except asyncio.CancelledError:
            if connection is not None:
                await connection.close()
            raise
        except Exception:
            LOGGER.exception("Unable to acquire Telegram polling lock; retrying")

        if connection is not None:
            try:
                await connection.close()
            except Exception:
                LOGGER.exception("Failed to close unused polling-lock connection")
        await asyncio.sleep(POLLING_LOCK_RETRY_SECONDS)


def get_port(value: str | None = None) -> int:
    """Parse and validate the HTTP listening port."""
    raw_port = value if value is not None else os.getenv("PORT", str(DEFAULT_PORT))
    try:
        port = int(raw_port)
    except (TypeError, ValueError) as exc:
        raise ValueError("PORT must be an integer between 1 and 65535") from exc

    if not 1 <= port <= 65535:
        raise ValueError("PORT must be an integer between 1 and 65535")
    return port


def get_forum_url(value: str | None = None) -> str:
    """Validate XF_URL and normalize it as a directory URL."""
    raw_url = value if value is not None else os.getenv("XF_URL", "")
    raw_url = raw_url.strip()
    parsed = urlsplit(raw_url)

    try:
        valid_port = parsed.port
    except ValueError as exc:
        raise ValueError("XF_URL contains an invalid port") from exc

    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError(
            "XF_URL must be an absolute http(s) URL without credentials, "
            "query, or fragment"
        )

    del valid_port
    return raw_url.rstrip("/") + "/"


def build_player_message(
    username: str, user_id: int, is_banned: bool, forum_url: str
) -> str:
    """Build an HTML-safe response containing the player's moderation status."""
    ban_status = "🔴 Забанен" if is_banned else "🟢 Не забанен"
    profile_url = urljoin(forum_url, f"index.php?members/{user_id}/")
    return (
        f"📋 <b>Информация об игроке: {escape(username)}</b>\n\n"
        f"🆔 ID на форуме: <code>{user_id}</code>\n"
        f"🛡️ Статус бана: {ban_status}\n"
        f'🔗 <a href="{escape(profile_url, quote=True)}">'
        "Открыть профиль на форуме</a>"
    )


def format_forum_date(value: object) -> str | None:
    """Format a XenForo Unix timestamp without failing on missing data."""
    if isinstance(value, bool):
        return None
    try:
        timestamp = int(value)
        if timestamp <= 0:
            return None
        return datetime.fromtimestamp(timestamp, tz=timezone.utc).strftime(
            "%d.%m.%Y %H:%M UTC"
        )
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def build_profile_message(
    requested_name: str, user_id: int, profile: dict, forum_url: str
) -> str:
    """Build a profile summary using only fields returned by XenForo."""
    username = str(profile.get("username") or requested_name)
    title = profile.get("user_title")
    profile_url = urljoin(forum_url, f"index.php?members/{user_id}/")
    lines = [
        f"👤 <b>Профиль игрока: {escape(username)}</b>",
        f"🆔 ID: <code>{user_id}</code>",
    ]

    if title:
        lines.append(f"🏷️ Статус: {escape(str(title))}")

    registered = format_forum_date(profile.get("register_date"))
    if registered:
        lines.append(f"📅 Регистрация: {registered}")

    if profile.get("message_count") is not None:
        lines.append(f"💬 Сообщений: <b>{escape(str(profile['message_count']))}</b>")

    if profile.get("trophy_points") is not None:
        lines.append(f"🏆 Очки достижений: <b>{escape(str(profile['trophy_points']))}</b>")

    last_activity = format_forum_date(profile.get("last_activity"))
    if last_activity:
        lines.append(f"🕒 Последняя активность: {last_activity}")

    lines.append(
        "🛡️ Наказание: "
        + ("🔴 Забанен" if bool(profile.get("is_banned", False)) else "🟢 Не забанен")
    )
    lines.extend(
        [
            "",
            f'🔗 <a href="{escape(profile_url, quote=True)}">Открыть профиль на форуме</a>',
        ]
    )
    return "\n".join(lines)


def build_main_keyboard(forum_url: str, is_owner: bool = False, panel_access: bool = False) -> InlineKeyboardMarkup:
    """Create a compact moderation-first navigation keyboard."""
    rows = [
        [InlineKeyboardButton(text="👤 Профиль форума", callback_data="menu:profile")],
        [InlineKeyboardButton(text="🛡 Проверить наказание", callback_data="menu:punish")],
        [InlineKeyboardButton(text="📊 Статистика форума", callback_data="menu:stats")],
    ]
    panel_url = os.getenv("PANEL_ORIGIN", "").strip().rstrip("/")
    if panel_access and panel_url.startswith("https://"):
        rows.append([InlineKeyboardButton(text="🖥 Открыть Mini App ZENTRIX", web_app=WebAppInfo(url=panel_url))])
    if is_owner:
        rows.append([InlineKeyboardButton(text="⚙️ Панель владельца", callback_data="owner_panel")])
    rows.append([InlineKeyboardButton(text="🌐 Открыть форум", url=forum_url)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_section_keyboard(section: str = "moderation") -> InlineKeyboardMarkup:
    """Build the moderation navigation menu."""
    rows = [
        [InlineKeyboardButton(text="⚠️ Предупредить", callback_data="owner:warn")],
        [InlineKeyboardButton(text="🔇 Выдать мут", callback_data="owner:mute")],
        [InlineKeyboardButton(text="🔊 Снять мут", callback_data="owner:unmute")],
        [InlineKeyboardButton(text="⚙️ Настройки группы", callback_data="owner:settings")],
        [InlineKeyboardButton(text="📜 Журнал модерации", callback_data="owner:modlog")],
        [InlineKeyboardButton(text="⬅️ Главное меню", callback_data="menu:home")],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_owner_keyboard() -> InlineKeyboardMarkup:
    """Owner-only controls; authorization is rechecked for every callback."""
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📊 Сводка", callback_data="owner:summary"), InlineKeyboardButton(text="👥 Подключённые группы", callback_data="owner:chats")],
        [InlineKeyboardButton(text="🆔 Мой Telegram ID", callback_data="owner:myid")],
        [InlineKeyboardButton(text="⚙️ Настройки группы", callback_data="owner:settings"), InlineKeyboardButton(text="📜 Журнал модерации", callback_data="owner:modlog")],
        [InlineKeyboardButton(text="➕ Подключить эту группу", callback_data="owner:connect")],
        [InlineKeyboardButton(text="⚠️ Предупредить", callback_data="owner:warn"), InlineKeyboardButton(text="🔇 Мут 10 мин", callback_data="owner:mute")],
        [InlineKeyboardButton(text="🔊 Снять мут", callback_data="owner:unmute")],
        [InlineKeyboardButton(text="💎 VIP-магазин", callback_data="owner:vip")],
        [InlineKeyboardButton(text="🎉 Конкурсы и промокоды", callback_data="owner:community:home")],
        [InlineKeyboardButton(text="⬅️ Главное меню", callback_data="menu:home")],
    ])


async def user_has_panel_access(user_id: int) -> bool:
    """Check whether a Telegram user may see the private Mini App launcher."""
    owner_raw = (os.getenv("OWNER_TELEGRAM_ID") or os.getenv("ADMIN_TELEGRAM_ID") or "").strip()
    owner_id = int(owner_raw) if owner_raw.isdigit() else 0
    if owner_id and user_id == owner_id:
        return True
    for permission in ("staff_view", "moderation", "reports", "support", "testing_review", "testing_manage"):
        if await has_permission(user_id, owner_id, permission):
            return True
    return False


async def health_check(_request: web.Request) -> web.Response:
    """Return a lightweight health-check response."""
    return web.Response(text="Telegram Bot is running!")


def _panel_origin(request: web.Request) -> str:
    return os.getenv("PANEL_ORIGIN", "").strip().rstrip("/")


def _panel_cors(request: web.Request, response: web.StreamResponse) -> web.StreamResponse:
    origin = request.headers.get("Origin", "")
    allowed_origins = {
        _panel_origin(request),
        os.getenv("PUBLIC_SITE_ORIGIN", "https://f-rum-bot-info.onrender.com").strip().rstrip("/"),
    }
    if origin and origin.rstrip("/") in allowed_origins:
        response.headers["Access-Control-Allow-Origin"] = origin.rstrip("/")
        response.headers["Access-Control-Allow-Credentials"] = "true"
        response.headers["Vary"] = "Origin"
    return response


@web.middleware
async def panel_cors_middleware(
    request: web.Request, handler
) -> web.StreamResponse:
    """Keep CORS headers on API errors so browsers can read the real response."""
    try:
        response = await handler(request)
    except web.HTTPException as exc:
        response = exc
    if request.path.startswith("/api/"):
        _panel_cors(request, response)
        response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    return response


def _panel_secret() -> bytes:
    secret = os.getenv("PANEL_SESSION_SECRET", "").strip()
    if len(secret) < 32:
        raise web.HTTPServiceUnavailable(text="Панель временно не настроена.")
    return secret.encode("utf-8")


def _telegram_login_valid(data: dict, bot_token: str) -> bool:
    received_hash = data.get("hash")
    if not isinstance(received_hash, str) or len(received_hash) != 64:
        return False
    check = {key: value for key, value in data.items() if key != "hash"}
    if not check or any(isinstance(value, (dict, list)) for value in check.values()):
        return False
    data_check = "\n".join(f"{key}={check[key]}" for key in sorted(check))
    secret_key = hashlib.sha256(bot_token.encode("utf-8")).digest()
    expected = hmac.new(secret_key, data_check.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, received_hash):
        return False
    try:
        auth_date = int(data.get("auth_date", "0"))
        user_id = int(data.get("id", "0"))
    except (TypeError, ValueError):
        return False
    return user_id > 0 and 0 <= int(time.time()) - auth_date <= 600


def _make_panel_session(user_id: int) -> str:
    expires = int(time.time()) + 3600
    payload = f"{user_id}.{expires}"
    signature = hmac.new(_panel_secret(), payload.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{payload}.{signature}"


def _panel_user(request: web.Request) -> int | None:
    """Resolve a signed panel session from a same-site cookie or Mini App bearer header."""
    token = request.cookies.get("panel_session", "")
    authorization = request.headers.get("Authorization", "")
    if authorization.startswith("Bearer "):
        token = authorization[7:].strip() or token
    try:
        user_text, expires_text, signature = token.split(".", 2)
        payload = f"{user_text}.{expires_text}"
        expected = hmac.new(_panel_secret(), payload.encode("ascii"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, signature) or int(expires_text) < int(time.time()):
            return None
        user_id = int(user_text)
    except (ValueError, UnicodeError, web.HTTPException):
        return None
    return user_id if user_id > 0 else None


async def panel_options(request: web.Request) -> web.Response:
    response = web.Response(status=204)
    response.headers["Access-Control-Allow-Methods"] = "GET,POST,PATCH,OPTIONS"
    response.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization"
    response.headers["Access-Control-Max-Age"] = "600"
    return _panel_cors(request, response)


async def panel_config(request: web.Request) -> web.Response:
    response = web.json_response({"bot_username": os.getenv("PANEL_BOT_USERNAME", "ViseRussiaHelpForumBot").lstrip("@")})
    return _panel_cors(request, response)


async def panel_login(request: web.Request) -> web.Response:
    if request.headers.get("Origin", "") != _panel_origin(request) or not _panel_origin(request):
        raise web.HTTPForbidden(text="Недопустимый источник запроса.")
    remote = request.remote or "unknown"
    if not PANEL_LOGIN_IP_LIMITER.allow(
        remote, limit=30, window_seconds=PANEL_LOGIN_WINDOW_SECONDS
    ):
        raise web.HTTPTooManyRequests(
            text="Слишком много попыток входа. Попробуйте позже.",
            headers={"Retry-After": str(PANEL_LOGIN_WINDOW_SECONDS)},
        )
    try:
        data = await request.json()
    except (ValueError, json.JSONDecodeError):
        raise web.HTTPBadRequest(text="Некорректные данные авторизации.")
    if not isinstance(data, dict):
        raise web.HTTPBadRequest(text="Некорректные данные авторизации.")
    bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    admin_id = os.getenv("ADMIN_TELEGRAM_ID", "").strip()
    if not bot_token or not _telegram_login_valid(data, bot_token):
        raise web.HTTPUnauthorized(text="Не удалось подтвердить вход через Telegram.")
    user_id = int(data.get("id", 0))
    if not PANEL_LOGIN_USER_LIMITER.allow(
        str(user_id), limit=6, window_seconds=PANEL_LOGIN_WINDOW_SECONDS
    ):
        raise web.HTTPTooManyRequests(
            text="Слишком много попыток входа для этого аккаунта. Попробуйте позже.",
            headers={"Retry-After": str(PANEL_LOGIN_WINDOW_SECONDS)},
        )
    auth_date = int(data["auth_date"])
    if not PANEL_LOGIN_REPLAY_GUARD.consume(
        data, expires_at=auth_date + 600, now=int(time.time())
    ):
        raise web.HTTPUnauthorized(text="Эти данные входа уже использованы. Откройте вход через Telegram заново.")
    owner_raw = (os.getenv("OWNER_TELEGRAM_ID") or os.getenv("ADMIN_TELEGRAM_ID") or "").strip()
    owner_id = int(owner_raw) if owner_raw.isdigit() else 0
    is_owner = bool(owner_id and user_id == owner_id)
    panel_permissions = ("staff_view", "moderation", "reports", "support", "testing_review", "testing_manage")
    has_panel_access = False
    for permission in panel_permissions:
        if await has_permission(user_id, owner_id, permission):
            has_panel_access = True
            break
    if not (is_owner or has_panel_access):
        raise web.HTTPForbidden(text="У этого аккаунта нет доступа к панели.")
    session_token = _make_panel_session(user_id)
    response = web.json_response({"ok": True, "session_token": session_token})
    response.set_cookie(
        "panel_session", session_token,
        max_age=3600, httponly=True, secure=True, samesite="None", path="/",
    )
    return _panel_cors(request, response)


def _telegram_webapp_data_valid(init_data: str, bot_token: str) -> dict | None:
    """Validate Telegram Mini App initData and return its signed fields."""
    if not init_data or len(init_data) > 8192:
        return None
    try:
        pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=True)
        data = dict(pairs)
        if len(data) != len(pairs):
            return None
        received_hash = data.pop("hash", "")
        # Telegram may also attach an Ed25519 signature intended for third-party
        # validation; bot-token HMAC validation excludes that field.
        data.pop("signature", None)
        if not isinstance(received_hash, str) or len(received_hash) != 64:
            return None
        data_check = "\n".join(f"{key}={data[key]}" for key in sorted(data))
        secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
        expected = hmac.new(secret_key, data_check.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, received_hash):
            return None
        auth_date = int(data.get("auth_date", "0"))
        user = json.loads(data.get("user", "{}"))
        user_id = int(user.get("id", 0)) if isinstance(user, dict) else 0
        if user_id <= 0 or not 0 <= int(time.time()) - auth_date <= 600:
            return None
        data["hash"] = received_hash
        data["id"] = str(user_id)
        return data
    except (TypeError, ValueError, json.JSONDecodeError):
        return None


async def panel_miniapp_login(request: web.Request) -> web.Response:
    """Authenticate a Telegram Mini App launch and issue the standard panel session."""
    if request.headers.get("Origin", "") != _panel_origin(request) or not _panel_origin(request):
        raise web.HTTPForbidden(text="Недопустимый источник запроса.")
    remote = request.remote or "unknown"
    if not PANEL_LOGIN_IP_LIMITER.allow(remote, limit=30, window_seconds=PANEL_LOGIN_WINDOW_SECONDS):
        raise web.HTTPTooManyRequests(
            text="Слишком много попыток входа. Попробуйте позже.",
            headers={"Retry-After": str(PANEL_LOGIN_WINDOW_SECONDS)},
        )
    try:
        payload = await request.json()
    except (ValueError, json.JSONDecodeError):
        raise web.HTTPBadRequest(text="Некорректные данные Mini App.")
    if not isinstance(payload, dict) or not isinstance(payload.get("init_data"), str):
        raise web.HTTPBadRequest(text="Отсутствуют данные запуска Telegram Mini App.")
    bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    data = _telegram_webapp_data_valid(payload["init_data"], bot_token) if bot_token else None
    if data is None:
        raise web.HTTPUnauthorized(text="Не удалось подтвердить запуск через Telegram. Откройте Mini App заново.")
    user_id = int(data["id"])
    if not PANEL_LOGIN_USER_LIMITER.allow(str(user_id), limit=6, window_seconds=PANEL_LOGIN_WINDOW_SECONDS):
        raise web.HTTPTooManyRequests(
            text="Слишком много попыток входа для этого аккаунта. Попробуйте позже.",
            headers={"Retry-After": str(PANEL_LOGIN_WINDOW_SECONDS)},
        )
    owner_raw = (os.getenv("OWNER_TELEGRAM_ID") or os.getenv("ADMIN_TELEGRAM_ID") or "").strip()
    owner_id = int(owner_raw) if owner_raw.isdigit() else 0
    is_owner = bool(owner_id and user_id == owner_id)
    panel_permissions = ("staff_view", "moderation", "reports", "support", "testing_review", "testing_manage")
    has_panel_access = False
    for permission in panel_permissions:
        if await has_permission(user_id, owner_id, permission):
            has_panel_access = True
            break
    if not (is_owner or has_panel_access):
        raise web.HTTPForbidden(text="У этого аккаунта нет доступа к закрытой панели ZENTRIX.")
    auth_date = int(data["auth_date"])
    if not PANEL_LOGIN_REPLAY_GUARD.consume(data, expires_at=auth_date + 600, now=int(time.time())):
        raise web.HTTPUnauthorized(text="Эти данные запуска уже использованы. Откройте Mini App заново.")
    response = web.json_response({"ok": True})
    response.set_cookie(
        "panel_session", _make_panel_session(user_id),
        max_age=3600, httponly=True, secure=True, samesite="None", path="/",
    )
    return _panel_cors(request, response)


async def panel_me(request: web.Request) -> web.Response:
    user_id = _panel_user(request)
    permissions = {
        "owner": False, "staff_view": False, "staff_manage": False, "moderation": False,
        "reports": False, "support": False, "testing_review": False,
        "testing_manage": False, "technical": False, "organizations": False,
        "settings": False,
    }
    if user_id is not None:
        owner_raw = (os.getenv("OWNER_TELEGRAM_ID") or os.getenv("ADMIN_TELEGRAM_ID") or "").strip()
        owner_id = int(owner_raw) if owner_raw.isdigit() else 0
        permissions["owner"] = bool(owner_id and user_id == owner_id)
        if permissions["owner"]:
            permissions = {key: True for key in permissions}
        elif owner_id:
            for key in permissions:
                if key != "owner":
                    permissions[key] = await has_permission(user_id, owner_id, key)
    response = web.json_response({
        "authenticated": user_id is not None, "user_id": user_id,
        "permissions": permissions,
    })
    return _panel_cors(request, response)


async def panel_logout(request: web.Request) -> web.Response:
    if not _panel_origin(request) or request.headers.get("Origin", "") != _panel_origin(request):
        raise web.HTTPForbidden(text="Недопустимый источник запроса.")
    response = web.json_response({"ok": True})
    response.del_cookie("panel_session", path="/", secure=True, httponly=True, samesite="None")
    return _panel_cors(request, response)


async def panel_dashboard(request: web.Request) -> web.Response:
    user_id = _panel_user(request)
    if user_id is None:
        response = web.json_response({"error": "Требуется авторизация."}, status=401)
        return _panel_cors(request, response)
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    can_view_overview = await has_permission(user_id, owner_id, "staff_view")
    can_review_tests = await has_permission(user_id, owner_id, "testing_review") or await has_permission(user_id, owner_id, "testing_manage")
    if not (can_view_overview or can_review_tests):
        return _panel_cors(request, web.json_response({"chats": [], "tests": [], "results": []}))
    pool = database._require_pool()
    chats = await pool.fetch(
        "SELECT chat_id, title, moderation_mode, created_at FROM registered_chats ORDER BY title"
    )
    tests = await pool.fetch(
        """SELECT t.id, t.title, t.chat_id, t.role_key, t.pass_score, t.is_active,
                  t.created_at, COUNT(r.id) AS attempts,
                  COUNT(r.id) FILTER (WHERE r.passed) AS passed_count
           FROM moderation_tests t LEFT JOIN moderation_test_results r ON r.test_id = t.id
           GROUP BY t.id ORDER BY t.created_at DESC LIMIT 100"""
    )
    recent = await pool.fetch(
        """SELECT r.test_id, r.user_id, r.score_percent, r.passed, r.role_assigned, r.created_at,
                  t.title AS test_title
           FROM moderation_test_results r JOIN moderation_tests t ON t.id = r.test_id
           ORDER BY r.created_at DESC LIMIT 50"""
    )
    payload = {
        "chats": ([{"chat_id": row["chat_id"], "title": row["title"],
                   "moderation_mode": row["moderation_mode"]} for row in chats] if can_view_overview else []),
        "tests": [{"id": row["id"], "title": row["title"], "chat_id": row["chat_id"],
                   "role_key": row["role_key"], "pass_score": row["pass_score"],
                   "is_active": row["is_active"], "attempts": row["attempts"],
                   "passed_count": row["passed_count"]} for row in tests],
        "results": [{"test_id": row["test_id"], "test_title": row["test_title"],
                     "user_id": row["user_id"], "score_percent": row["score_percent"],
                     "passed": row["passed"], "role_assigned": row["role_assigned"],
                     "created_at": row["created_at"].isoformat()} for row in recent],
    }
    response = web.json_response(payload)
    return _panel_cors(request, response)


async def panel_moderation(request: web.Request) -> web.Response:
    """Return real moderation reports, audit events and known group members."""
    user_id = _panel_user(request)
    if user_id is None:
        return _panel_cors(request, web.json_response({"error": "Требуется авторизация."}, status=401))

    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    if not (await has_permission(user_id, owner_id, "moderation") or await has_permission(user_id, owner_id, "reports")):
        return _panel_cors(request, web.json_response({"summary": {"open_reports": 0, "events_week": 0, "members_count": 0, "warned_members": 0}, "reports": [], "events": [], "members": []}))
    pool = database._require_pool()
    summary = await pool.fetchrow(
        """SELECT
             (SELECT COUNT(*) FROM moderation_reports WHERE status = 'open') AS open_reports,
             (SELECT COUNT(*) FROM moderation_events
                WHERE created_at >= NOW() - INTERVAL '7 days') AS events_week,
             (SELECT COUNT(DISTINCT user_id) FROM chat_member_activity) AS members_count,
             (SELECT COUNT(*) FROM moderation_warnings WHERE warning_count > 0) AS warned_members"""
    )
    reports = await pool.fetch(
        """SELECT r.id, r.chat_id, COALESCE(c.title, '') AS chat_title,
                  r.reporter_id, r.target_id, r.reason, r.created_at
           FROM moderation_reports r
           LEFT JOIN registered_chats c ON c.chat_id = r.chat_id
           WHERE r.status = 'open'
           ORDER BY r.created_at ASC LIMIT 100"""
    )
    events = await pool.fetch(
        """SELECT e.chat_id, COALESCE(c.title, '') AS chat_title,
                  e.actor_id, e.target_id, e.action, e.details, e.created_at
           FROM moderation_events e
           LEFT JOIN registered_chats c ON c.chat_id = e.chat_id
           ORDER BY e.created_at DESC, e.id DESC LIMIT 50"""
    )
    members = await pool.fetch(
        """SELECT a.chat_id, COALESCE(c.title, '') AS chat_title,
                  a.user_id, a.username, a.display_name, a.message_count,
                  a.first_seen_at, COALESCE(w.warning_count, 0) AS warning_count,
                  COALESCE(rd.title, '') AS role_title
           FROM chat_member_activity a
           LEFT JOIN registered_chats c ON c.chat_id = a.chat_id
           LEFT JOIN moderation_warnings w
             ON w.chat_id = a.chat_id AND w.user_id = a.user_id
           LEFT JOIN chat_member_roles mr
             ON mr.chat_id = a.chat_id AND mr.user_id = a.user_id
           LEFT JOIN chat_role_definitions rd
             ON rd.chat_id = mr.chat_id AND rd.role_key = mr.role_key
           ORDER BY a.message_count DESC, a.first_seen_at DESC LIMIT 100"""
    )
    payload = {
        "summary": {key: int(summary[key] or 0) for key in
                    ("open_reports", "events_week", "members_count", "warned_members")},
        "reports": [{
            "id": row["id"], "chat_id": row["chat_id"], "chat_title": row["chat_title"],
            "reporter_id": row["reporter_id"], "target_id": row["target_id"],
            "reason": row["reason"], "created_at": row["created_at"].isoformat(),
        } for row in reports],
        "events": [{
            "chat_id": row["chat_id"], "chat_title": row["chat_title"],
            "actor_id": row["actor_id"], "target_id": row["target_id"],
            "action": row["action"], "details": row["details"],
            "created_at": row["created_at"].isoformat(),
        } for row in events],
        "members": [{
            "chat_id": row["chat_id"], "chat_title": row["chat_title"],
            "user_id": row["user_id"], "username": row["username"],
            "display_name": row["display_name"], "message_count": row["message_count"],
            "warning_count": row["warning_count"], "role_title": row["role_title"],
            "first_seen_at": row["first_seen_at"].isoformat(),
        } for row in members],
    }
    return _panel_cors(request, web.json_response(payload))


async def panel_system_staff(request: web.Request) -> web.Response:
    """Return the global staff roster, role catalogue and audit to the owner."""
    owner_id = await _panel_require_owner(request)
    staff = await database.list_system_staff()
    history = await database.get_system_staff_log(limit=100)
    roles = [{
        "key": role.key, "title": role.title, "department": role.department,
        "department_title": DEPARTMENT_TITLES.get(role.department, "Прочие должности"),
        "rank": role.rank, "permissions": sorted(role.permissions),
    } for role in ROLE_CATALOG.values()]
    return _panel_cors(request, web.json_response({
        "owner_id": owner_id, "roles": roles, "departments": DEPARTMENT_TITLES,
        "staff": [{
            "user_id": row["user_id"], "role_key": row["role_key"],
            "role_title": ROLE_CATALOG[row["role_key"]].title if row["role_key"] in ROLE_CATALOG else SYSTEM_ROLE_DEFINITIONS.get(row["role_key"], {}).get("title", row["role_key"]),
            "assigned_by": row["assigned_by"], "assigned_at": row["assigned_at"].isoformat(),
        } for row in staff],
        "history": [{
            "actor_id": row["actor_id"], "target_id": row["target_id"],
            "action": row["action"], "details": row["details"],
            "created_at": row["created_at"].isoformat(),
        } for row in history],
    }))


async def panel_assign_system_staff(request: web.Request) -> web.Response:
    """Assign a catalogue role using the same atomic hierarchy guard as bot commands."""
    actor_id = await _panel_require_owner(request)
    try:
        data = await request.json()
        target_id = int(data.get("user_id", 0)) if isinstance(data, dict) else 0
        requested_role = str(data.get("role_key", "")).strip() if isinstance(data, dict) else ""
    except (ValueError, TypeError, json.JSONDecodeError):
        raise web.HTTPBadRequest(text="Передайте корректный Telegram ID и должность.")
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    if target_id <= 0 or target_id == owner_id or target_id == actor_id:
        raise web.HTTPBadRequest(text="Нельзя назначить должность владельцу, себе или некорректному ID.")
    if requested_role not in ROLE_CATALOG:
        raise web.HTTPBadRequest(text="Выберите должность из каталога.")
    role_ranks = {key: value["rank"] for key, value in SYSTEM_ROLE_DEFINITIONS.items()}
    assigned = await database.assign_system_role_guarded(target_id, requested_role, actor_id, owner_id, role_ranks)
    if not assigned:
        return _panel_cors(request, web.json_response({"error": "Назначение отклонено: проверьте иерархию должностей."}, status=409))
    return _panel_cors(request, web.json_response({"ok": True, "user_id": target_id, "role_key": requested_role}))


async def panel_remove_system_staff(request: web.Request) -> web.Response:
    """Remove a global staff role without bypassing rank protections."""
    actor_id = await _panel_require_owner(request)
    try:
        data = await request.json()
        target_id = int(data.get("user_id", 0)) if isinstance(data, dict) else 0
    except (ValueError, TypeError, json.JSONDecodeError):
        raise web.HTTPBadRequest(text="Передайте корректный Telegram ID.")
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    if target_id <= 0 or target_id in {owner_id, actor_id}:
        raise web.HTTPBadRequest(text="Нельзя снять должность владельца, себе или некорректному ID.")
    role_ranks = {key: value["rank"] for key, value in SYSTEM_ROLE_DEFINITIONS.items()}
    removed = await database.remove_system_role_guarded(target_id, actor_id, owner_id, role_ranks)
    if not removed:
        return _panel_cors(request, web.json_response({"error": "Снятие отклонено: сотрудник не найден или защищён иерархией."}, status=409))
    return _panel_cors(request, web.json_response({"ok": True, "user_id": target_id}))


async def panel_global_blacklist_history(request: web.Request) -> web.Response:
    """Return the global blacklist audit trail to the bot owner only."""
    await _panel_require_owner(request)
    rows = await database.get_global_blacklist_history(limit=200)
    payload = [{
        "target_id": row["target_id"],
        "actor_id": row["actor_id"],
        "action": row["action"],
        "reason": row["reason"],
        "created_at": row["created_at"].isoformat(),
    } for row in rows]
    return _panel_cors(request, web.json_response({"events": payload}))


async def panel_close_report(request: web.Request) -> web.Response:
    """Close one report for its own chat and record the action in the audit log."""
    if not _panel_origin(request) or request.headers.get("Origin", "") != _panel_origin(request):
        raise web.HTTPForbidden(text="Недопустимый источник запроса.")
    user_id = _panel_user(request)
    if user_id is None:
        return _panel_cors(request, web.json_response({"error": "Требуется авторизация."}, status=401))
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    if not await has_permission(user_id, owner_id, "reports"):
        return _panel_cors(request, web.json_response({"error": "Недостаточно прав."}, status=403))

    report_id = int(request.match_info["report_id"])
    pool = database._require_pool()
    async with pool.acquire() as connection:
        async with connection.transaction():
            report = await connection.fetchrow(
                """UPDATE moderation_reports
                   SET status = 'closed', closed_by = $2, closed_at = NOW()
                   WHERE id = $1 AND status = 'open'
                   RETURNING chat_id, target_id""",
                report_id, user_id,
            )
            if report is None:
                return _panel_cors(request, web.json_response(
                    {"ok": False, "error": "Жалоба не найдена или уже закрыта."}, status=404
                ))
            await connection.execute(
                """INSERT INTO moderation_events
                   (chat_id, actor_id, target_id, action, details)
                   VALUES ($1, $2, $3, 'report_closed', $4)""",
                report["chat_id"], user_id, report["target_id"], f"Жалоба #{report_id}",
            )
    return _panel_cors(request, web.json_response({"ok": True, "report_id": report_id}))


def _panel_json_body(data: object) -> dict:
    if not isinstance(data, dict):
        raise web.HTTPBadRequest(text="Ожидается JSON-объект.")
    return data


async def _panel_require_owner(request: web.Request) -> int:
    if not _panel_origin(request) or request.headers.get("Origin", "") != _panel_origin(request):
        raise web.HTTPForbidden(text="Недопустимый источник запроса.")
    user_id = _panel_user(request)
    if user_id is None:
        raise web.HTTPUnauthorized(text="Требуется авторизация.")
    owner_id = os.getenv("OWNER_TELEGRAM_ID", "").strip()
    if not owner_id.isdigit() or user_id != int(owner_id):
        raise web.HTTPForbidden(text="Управление ролями доступно только владельцу бота.")
    return user_id


async def panel_people(request: web.Request) -> web.Response:
    """List members and role definitions for the owner-only people workspace."""
    await _panel_require_owner(request)
    pool = database._require_pool()
    chat_id_raw = request.query.get("chat_id", "").strip()
    chats = await pool.fetch(
        "SELECT chat_id, title FROM registered_chats ORDER BY title"
    )
    selected_chat_id = None
    if chat_id_raw:
        try:
            selected_chat_id = int(chat_id_raw)
        except ValueError:
            return _panel_cors(request, web.json_response({"error": "Некорректный ID группы."}, status=400))
        if not await database.is_chat_registered(selected_chat_id):
            return _panel_cors(request, web.json_response({"error": "Группа не найдена."}, status=404))
    query = request.query.get("q", "").strip()[:80]
    if selected_chat_id is None:
        members = await pool.fetch(
            """SELECT a.chat_id, COALESCE(c.title, '') AS chat_title, a.user_id,
                      a.username, a.display_name, a.message_count, a.first_seen_at,
                      COALESCE(w.warning_count, 0) AS warning_count,
                      COALESCE(r.title, 'Участник') AS role_title,
                      COALESCE(r.role_key, '') AS role_key,
                      COALESCE(r.priority, 0) AS priority
               FROM chat_member_activity a
               LEFT JOIN registered_chats c ON c.chat_id = a.chat_id
               LEFT JOIN moderation_warnings w ON w.chat_id = a.chat_id AND w.user_id = a.user_id
               LEFT JOIN chat_member_roles mr ON mr.chat_id = a.chat_id AND mr.user_id = a.user_id
               LEFT JOIN chat_role_definitions r ON r.chat_id = mr.chat_id AND r.role_key = mr.role_key
               WHERE ($1 = '' OR a.username ILIKE '%' || $1 || '%'
                      OR a.display_name ILIKE '%' || $1 || '%'
                      OR a.user_id::text = $1)
               ORDER BY a.message_count DESC, a.first_seen_at DESC LIMIT 250""",
            query,
        )
        roles = []
    else:
        members = await pool.fetch(
            """SELECT a.chat_id, COALESCE(c.title, '') AS chat_title, a.user_id,
                      a.username, a.display_name, a.message_count, a.first_seen_at,
                      COALESCE(w.warning_count, 0) AS warning_count,
                      COALESCE(r.title, 'Участник') AS role_title,
                      COALESCE(r.role_key, '') AS role_key,
                      COALESCE(r.priority, 0) AS priority
               FROM chat_member_activity a
               LEFT JOIN registered_chats c ON c.chat_id = a.chat_id
               LEFT JOIN moderation_warnings w ON w.chat_id = a.chat_id AND w.user_id = a.user_id
               LEFT JOIN chat_member_roles mr ON mr.chat_id = a.chat_id AND mr.user_id = a.user_id
               LEFT JOIN chat_role_definitions r ON r.chat_id = mr.chat_id AND r.role_key = mr.role_key
               WHERE a.chat_id = $1 AND ($2 = '' OR a.username ILIKE '%' || $2 || '%'
                      OR a.display_name ILIKE '%' || $2 || '%'
                      OR a.user_id::text = $2)
               ORDER BY a.message_count DESC, a.first_seen_at DESC LIMIT 250""",
            selected_chat_id, query,
        )
        roles = await database.get_chat_role_definitions(selected_chat_id)
    payload = {
        "selected_chat_id": selected_chat_id,
        "chats": [{"chat_id": row["chat_id"], "title": row["title"]} for row in chats],
        "roles": [{"role_key": row["role_key"], "title": row["title"],
                   "priority": row["priority"], "is_system": row["is_system"]} for row in roles],
        "members": [{
            "chat_id": row["chat_id"], "chat_title": row["chat_title"],
            "user_id": row["user_id"], "username": row["username"],
            "display_name": row["display_name"], "message_count": row["message_count"],
            "warning_count": row["warning_count"], "role_title": row["role_title"],
            "role_key": row["role_key"], "priority": row["priority"],
            "first_seen_at": row["first_seen_at"].isoformat(),
        } for row in members],
    }
    return _panel_cors(request, web.json_response(payload))



async def panel_member_history(request: web.Request) -> web.Response:
    """Return one member's moderation profile and recent audit history (owner only)."""
    await _panel_require_owner(request)
    try:
        chat_id = int(request.match_info["chat_id"])
        user_id = int(request.match_info["user_id"])
    except (KeyError, TypeError, ValueError):
        raise web.HTTPBadRequest(text="Некорректный ID группы или участника.")
    if chat_id >= 0 or user_id <= 0:
        raise web.HTTPBadRequest(text="Некорректный ID группы или участника.")
    if not await database.is_chat_registered(chat_id):
        raise web.HTTPNotFound(text="Группа не найдена.")

    category = request.query.get("category", "").strip().lower() or None
    if category not in (None, "moderation", "roles"):
        raise web.HTTPBadRequest(text="Некорректный тип события.")
    actor_raw = request.query.get("actor_id", "").strip()
    try:
        actor_id_filter = int(actor_raw) if actor_raw else None
    except ValueError:
        raise web.HTTPBadRequest(text="Некорректный ID модератора.")
    if actor_id_filter is not None and actor_id_filter <= 0:
        raise web.HTTPBadRequest(text="Некорректный ID модератора.")

    pool = database._require_pool()
    member = await pool.fetchrow(
        """SELECT a.chat_id, COALESCE(c.title, '') AS chat_title,
                  a.user_id, a.username, a.display_name, a.message_count,
                  a.first_seen_at, COALESCE(w.warning_count, 0) AS warning_count,
                  COALESCE(r.title, 'Участник') AS role_title,
                  COALESCE(r.priority, 0) AS priority
           FROM chat_member_activity a
           LEFT JOIN registered_chats c ON c.chat_id = a.chat_id
           LEFT JOIN moderation_warnings w
             ON w.chat_id = a.chat_id AND w.user_id = a.user_id
           LEFT JOIN chat_member_roles mr
             ON mr.chat_id = a.chat_id AND mr.user_id = a.user_id
           LEFT JOIN chat_role_definitions r
             ON r.chat_id = mr.chat_id AND r.role_key = mr.role_key
           WHERE a.chat_id = $1 AND a.user_id = $2""",
        chat_id, user_id,
    )
    if member is None:
        raise web.HTTPNotFound(text="Участник не найден в этой группе.")

    events = await pool.fetch(
        """SELECT actor_id, action, details, created_at, category
           FROM (
             SELECT id, actor_id, action, details, created_at, 'moderation'::text AS category
             FROM moderation_events
             WHERE chat_id = $1 AND target_id = $2
             UNION ALL
             SELECT id, actor_id, action, details, created_at, 'roles'::text AS category
             FROM chat_role_audit
             WHERE chat_id = $1 AND target_id = $2
           ) history
           WHERE ($3::text IS NULL OR category = $3)
             AND ($4::bigint IS NULL OR actor_id = $4)
           ORDER BY created_at DESC, id DESC
           LIMIT 100""",
        chat_id, user_id, category, actor_id_filter,
    )
    payload = {
        "member": {
            "chat_id": member["chat_id"],
            "chat_title": member["chat_title"],
            "user_id": member["user_id"],
            "username": member["username"],
            "display_name": member["display_name"],
            "message_count": member["message_count"],
            "warning_count": member["warning_count"],
            "role_title": member["role_title"],
            "priority": member["priority"],
            "first_seen_at": member["first_seen_at"].isoformat(),
        },
        "events": [{
            "actor_id": row["actor_id"],
            "action": row["action"],
            "category": row["category"],
            "details": row["details"],
            "created_at": row["created_at"].isoformat(),
        } for row in events],
    }
    return _panel_cors(request, web.json_response(payload))


async def panel_assign_member_role(request: web.Request) -> web.Response:
    actor_id = await _panel_require_owner(request)
    try:
        data = _panel_json_body(await request.json())
        chat_id = int(data.get("chat_id", 0))
        target_id = int(data.get("user_id", 0))
        role_key = str(data.get("role_key", "")).strip()
    except (ValueError, TypeError, json.JSONDecodeError):
        raise web.HTTPBadRequest(text="Проверьте ID группы, участника и ключ роли.")
    if chat_id == 0 or target_id <= 0 or not role_key or len(role_key) > 40:
        raise web.HTTPBadRequest(text="Проверьте ID группы, участника и ключ роли.")
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    if target_id in {actor_id, owner_id}:
        raise web.HTTPForbidden(text="Нельзя менять роль владельца или назначать роль самому себе.")
    if not await database.is_chat_registered(chat_id):
        raise web.HTTPNotFound(text="Группа не найдена.")
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        raise web.HTTPServiceUnavailable(text="Telegram Bot API не настроен.")
    telegram_bot = Bot(token=token)
    try:
        try:
            member = await telegram_bot.get_chat_member(chat_id, target_id)
        except Exception:
            return _panel_cors(request, web.json_response(
                {"error": "Не удалось подтвердить, что пользователь состоит в этой группе."}, status=422
            ))
        if member.status in {"creator", "administrator"} or (
            member.status == "restricted" and not getattr(member, "is_member", False)
        ):
            return _panel_cors(request, web.json_response(
                {"error": "Роли панели нельзя назначать владельцам и администраторам Telegram."}, status=409
            ))
        if member.status in {"left", "kicked"}:
            return _panel_cors(request, web.json_response(
                {"error": "Пользователь больше не состоит в группе."}, status=409
            ))
    finally:
        await telegram_bot.session.close()
    assigned = await database.assign_chat_role_guarded(
        chat_id, target_id, role_key, actor_id, 100
    )
    if not assigned:
        return _panel_cors(request, web.json_response(
            {"error": "Назначение отклонено: проверьте роль, иммунитет и текущий приоритет участника."},
            status=409,
        ))
    return _panel_cors(request, web.json_response({"ok": True, "user_id": target_id, "role_key": role_key}))


async def panel_remove_member_role(request: web.Request) -> web.Response:
    actor_id = await _panel_require_owner(request)
    try:
        data = _panel_json_body(await request.json())
        chat_id = int(data.get("chat_id", 0))
        target_id = int(data.get("user_id", 0))
    except (ValueError, TypeError, json.JSONDecodeError):
        raise web.HTTPBadRequest(text="Проверьте ID группы и участника.")
    if chat_id == 0 or target_id <= 0:
        raise web.HTTPBadRequest(text="Проверьте ID группы и участника.")
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    if target_id in {actor_id, owner_id}:
        raise web.HTTPForbidden(text="Нельзя снимать роль владельца или собственную роль.")
    if not await database.is_chat_registered(chat_id):
        raise web.HTTPNotFound(text="Группа не найдена.")
    removed = await database.remove_chat_role_guarded(chat_id, target_id, actor_id, 100)
    if not removed:
        return _panel_cors(request, web.json_response(
            {"error": "Роль отсутствует или её приоритет нельзя изменить."}, status=409
        ))
    return _panel_cors(request, web.json_response({"ok": True, "user_id": target_id}))


async def start_web_server(port: int, bot: Bot) -> web.AppRunner:
    """Start health-check and authenticated admin-panel API endpoints."""
    app = web.Application(middlewares=[panel_cors_middleware], client_max_size=32 * 1024)
    app["bot"] = bot
    app.router.add_get("/", health_check)
    app.router.add_get("/health", health_check)
    app.router.add_route("OPTIONS", "/api/{tail:.*}", panel_options)
    app.router.add_get("/api/config", panel_config)
    app.router.add_post("/api/auth/telegram", panel_login)
    app.router.add_post("/api/auth/telegram-webapp", panel_miniapp_login)
    app.router.add_get("/api/me", panel_me)
    app.router.add_post("/api/logout", panel_logout)
    app.router.add_get("/api/dashboard", panel_dashboard)
    app.router.add_get("/api/moderation", panel_moderation)
    app.router.add_get("/api/blacklist/history", panel_global_blacklist_history)
    app.router.add_get("/api/system/staff", panel_system_staff)
    app.router.add_post("/api/system/staff", panel_assign_system_staff)
    app.router.add_post("/api/system/staff/remove", panel_remove_system_staff)
    app.router.add_get("/api/people", panel_people)
    app.router.add_get("/api/members/{chat_id:-[0-9]+}/{user_id:[0-9]+}/history", panel_member_history)
    app.router.add_post("/api/members/role", panel_assign_member_role)
    app.router.add_post("/api/members/role/remove", panel_remove_member_role)
    app.router.add_post("/api/reports/{report_id:[0-9]+}/close", panel_close_report)
    register_support_routes(app)
    register_content_routes(app)
    runner = web.AppRunner(app, access_log=LOGGER)
    await runner.setup()

    try:
        site = web.TCPSite(runner, host="0.0.0.0", port=port)
        await site.start()
    except BaseException:
        await runner.cleanup()
        raise

    LOGGER.info("Health-check and admin API server listening on 0.0.0.0:%s", port)
    return runner


async def find_forum_user(
    session: aiohttp.ClientSession,
    forum_url: str,
    username: str,
    api_key: str,
) -> tuple[int | None, dict | None]:
    """Look up a forum user and return their ID and profile data."""
    headers = {"XF-Api-Key": api_key, "Accept": "application/json"}
    lookup_url = urljoin(forum_url, "api/users/find-name")

    async with session.get(
        lookup_url,
        params={"username": username},
        headers=headers,
    ) as response:
        if response.status == 404:
            return None, None
        response.raise_for_status()
        lookup_data = await response.json()

    if not isinstance(lookup_data, dict):
        raise ValueError("Unexpected XenForo user lookup response")

    user = lookup_data.get("user")
    if not isinstance(user, dict):
        return None, None

    raw_user_id = user.get("user_id")
    if isinstance(raw_user_id, bool):
        return None, None
    try:
        user_id = int(raw_user_id)
    except (TypeError, ValueError):
        return None, None
    if user_id <= 0:
        return None, None

    profile_url = urljoin(forum_url, f"api/users/{user_id}")
    async with session.get(profile_url, headers=headers) as response:
        if response.status == 404:
            return None, None
        response.raise_for_status()
        profile_data = await response.json()

    if not isinstance(profile_data, dict):
        raise ValueError("Unexpected XenForo profile response")

    profile = profile_data.get("user")
    if not isinstance(profile, dict):
        raise ValueError("XenForo profile response does not contain a user object")

    return user_id, profile


def build_stats_message(stats: dict, forum_url: str) -> str:
    """Format the official XenForo site statistics response."""
    totals = stats.get("totals")
    totals = totals if isinstance(totals, dict) else stats
    online = stats.get("online")
    online = online if isinstance(online, dict) else {}

    def number(value: object) -> str | None:
        if isinstance(value, bool):
            return None
        try:
            parsed = int(value)
        except (TypeError, ValueError, OverflowError):
            return None
        return f"{parsed:,}".replace(",", " ")

    labels = (("threads", "🧵 Тем"), ("messages", "💬 Сообщений"), ("users", "👥 Пользователей"))
    lines = ["📊 <b>Статистика форума VISE RUSSIA</b>", ""]
    for key, label in labels:
        value = number(totals.get(key))
        if value is not None:
            lines.append(f"{label}: <b>{value}</b>")

    online_total = number(online.get("total"))
    if online_total is not None:
        lines.extend(["", f"🟢 Сейчас онлайн: <b>{online_total}</b>"])
        members = number(online.get("members"))
        guests = number(online.get("guests"))
        if members is not None:
            lines.append(f"   • Участников: {members}")
        if guests is not None:
            lines.append(f"   • Гостей: {guests}")

    latest_user = stats.get("latest_user")
    if len(lines) == 2 and not (isinstance(latest_user, dict) and latest_user.get("username")):
        return "⚠️ Форум не вернул доступные статистические данные."
    if isinstance(latest_user, dict) and latest_user.get("username"):
        lines.extend(["", f"🆕 Последний участник: <b>{escape(str(latest_user['username']))}</b>"])
    lines.extend(["", f'<a href="{escape(forum_url, quote=True)}">Открыть форум</a>'])
    return "\n".join(lines)


async def fetch_forum_stats(session: aiohttp.ClientSession, forum_url: str, api_key: str) -> dict:
    """Retrieve site statistics and log safe metadata if a firewall intercepts the API."""
    headers = {"XF-Api-Key": api_key, "Accept": "application/json"}
    request_url = urljoin(forum_url, "api/stats/")
    async with session.get(request_url, headers=headers, allow_redirects=True) as response:
        final_url = urlsplit(str(response.url))
        content_type = response.headers.get("Content-Type", "")
        location = response.headers.get("Location", "")
        location_url = urlsplit(location) if location else None
        LOGGER.info(
            "XenForo stats HTTP response: status=%s content_type=%r final_host=%r "
            "final_path=%r server=%r cf_ray_present=%s redirect_host=%r",
            response.status,
            content_type[:120],
            final_url.hostname,
            final_url.path[:180],
            response.headers.get("Server", "")[:80],
            bool(response.headers.get("CF-Ray")),
            location_url.hostname if location_url else None,
        )
        response.raise_for_status()
        if "json" not in content_type.lower():
            raise ValueError(
                f"XenForo stats endpoint returned non-JSON content type: {content_type[:120]!r}"
            )
        payload = await response.json()
    if not isinstance(payload, dict):
        raise ValueError("Unexpected XenForo statistics response")
    return payload


async def ping_command(message: Message) -> None:
    """Check bot responsiveness and PostgreSQL connectivity."""
    started = time.perf_counter()
    try:
        pool = database._require_pool()
        await pool.fetchval("SELECT 1")
    except Exception:
        LOGGER.exception("Ping database check failed")
        await message.answer("🏓 Бот отвечает.\n🗄 База данных: недоступна.")
        return
    elapsed_ms = (time.perf_counter() - started) * 1000
    await message.answer(
        "🏓 <b>Pong!</b> Бот работает.\n"
        "🗄 База данных: доступна.\n"
        f"⏱ Проверка БД: <b>{elapsed_ms:.0f} мс</b>",
        parse_mode="HTML",
    )


async def send_forum_stats(message: Message) -> None:
    api_key = os.getenv("XF_API_KEY", "").strip()
    if not api_key:
        LOGGER.error("XF_API_KEY is not configured")
        await message.answer("⚠️ Статистика временно недоступна: не настроен API форума.")
        return
    try:
        forum_url = get_forum_url()
        async with aiohttp.ClientSession(timeout=REQUEST_TIMEOUT) as session:
            stats = await fetch_forum_stats(session, forum_url, api_key)
        await message.answer(build_stats_message(stats, forum_url), parse_mode="HTML", disable_web_page_preview=True)
    except (ValueError, aiohttp.ClientError, asyncio.TimeoutError) as exc:
        LOGGER.warning("XenForo statistics request failed: %s: %s", type(exc).__name__, str(exc)[:200])
        await message.answer("⚠️ Не удалось получить статистику форума. Попробуйте позже.")
    except Exception:
        LOGGER.exception("Unexpected error while fetching forum statistics")
        await message.answer("⚠️ Не удалось получить статистику форума. Попробуйте позже.")


async def cmd_start(message: Message) -> None:
    if not message.from_user:
        return
    if not await has_consent(message.from_user.id):
        await show_consent_prompt(message)
        return
    if not await has_subscription_choice(message.from_user.id):
        await show_subscription_prompt(message)
    if await handle_test_start(message):
        return
    try:
        forum_url = get_forum_url()
    except ValueError:
        LOGGER.exception("XF_URL configuration is invalid")
        await message.answer("⚠️ Сервис временно недоступен: неверно настроен адрес форума.")
        return

    panel_access = await user_has_panel_access(message.from_user.id)
    is_owner = message.from_user.id == int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    await message.answer(
        "✦ <b>ZENTRIX</b> · управление Telegram-сообществами\n"
        "<i>Управляй. Защищай. Развивай.</i>\n\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "🛡 <b>Модерация</b> — предупреждения, ограничения, жалобы и журнал действий.\n"
        "👥 <b>Роли и команда</b> — гибкие права участников и системные должности.\n"
        "🎓 <b>Тестирование</b> — проверка кандидатов и назначение разрешённых ролей.\n"
        "💎 <b>Сообщество</b> — VIP, конкурсы, события и поддержка.\n\n"
        "🚀 <b>Быстрый старт</b>\n"
        "Добавьте бота в группу и выдайте необходимые права. Затем владелец подключает её командой /connect.\n\n"
        "📚 Команда /help покажет доступные инструменты. Если команда недоступна, бот сообщит об ограничении доступа.",
        parse_mode="HTML",
        reply_markup=build_main_keyboard(forum_url, is_owner=is_owner, panel_access=panel_access),
    )


async def cmd_help(message: Message) -> None:
    """Show a structured guide to public, moderation, role and test commands."""
    await message.answer(
        "✦ <b>ZENTRIX — центр команд</b>\n"
        "<i>Модерация · роли · поддержка · инструменты сообщества</i>\n\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "👤 <b>Форум</b>\n"
        "/profile НИК — открыть профиль участника\n"
        "/punish НИК — проверить статус наказания\n"
        "/stats — личная статистика участника группы\n"
        "/forumstats — статистика форума\n"
        "/ping — проверить работу бота\n\n"
        "🛡 <b>Модерация группы</b>\n"
        "/warn ID — выдать предупреждение\n"
        "/warns ID — посмотреть текущие предупреждения\n"
        "/warnhistory ID — история предупреждений\n"
        "/warnlist — список участников с предупреждениями\n"
        "/clearwarns ID — сбросить предупреждения\n"
        "/banlist — блокировки из журнала бота\n"
        "/baninfo ID — последнее действие блокировки\n"
        "/mute ID — ограничить на 10 минут\n"
        "/unmute ID — снять ограничение\n"
        "/ban ID · /unban ID — блокировка и разблокировка\n"
        "/kick ID — исключить участника\n"
        "/purge N — удалить последние 1–100 сообщений\n"
        "/modstats — статистика за 7 дней\n"
        "/modlog — журнал действий\n\n"
        "/admins — список администраторов группы\n"
        "/chatinfo — информация о группе\n"
        "/rules — правила группы\n"
        "/setrules ТЕКСТ — установить правила (для администраторов)\n"
        "⚙️ <b>Настройки и обращения</b>\n"
        "/settings — антифлуд и политика ссылок\n"
        "/report ПРИЧИНА — пожаловаться (ответом на сообщение)\n"
        "/reports — очередь жалоб\n"
        "/reportclose ID — закрыть жалобу\n"
        "/blacklist add ID ПРИЧИНА — добавить в общий список\n"
        "/blacklist del ID · /blacklist list — удалить или посмотреть\n"
        "/nick set ИМЯ — установить ник ответом на сообщение\n"
        "/nick ID — посмотреть ник участника\n\n"
        "👥 <b>Роли и права группы</b>\n"
        "/roles — список ролей и приоритетов\n"
        "/newrole НАЗВАНИЕ ПРИОРИТЕТ — создать роль (80+)\n"
        "/delrole КЛЮЧ — удалить неиспользуемую роль\n"
        "/chatrole ID КЛЮЧ — назначить роль\n"
        "/removerole ID — снять роль\n"
        "/editcmd КОМАНДА ПРИОРИТЕТ — настроить доступ (80+)\n"
        "/cmdperms — посмотреть пороги доступа к командам (80+)\n"
        "/rolelog — история изменений ролей (80+)\n"
        "/gm ID on|off — иммунитет участника (80+)\n"
        "/role add ID · /role del ID · /role list — управление модераторами\n\n"
        "🎓 <b>Тестирование и команда</b>\n"
        "/createtest — создать тест (системный приоритет 80+)\n"
        "/testadd — добавить вопрос\n"
        "/sendtest ID ТЕСТА — отправить приглашение\n"
        "/testresults ID — посмотреть результаты\n"
        "/myrole · /staff · /staffinfo ID — информация о команде\n"
        "/staffroles — список должностей для заявки\n"
        "/apply КЛЮЧ | ТЕКСТ — подать заявку в команду (личный чат)\n"
        "/applications — очередь заявок\n"
        "/applicationapprove ID · /applicationreject ID ПРИЧИНА — решение по заявке\n"
        "/setrole ID КЛЮЧ · /staffremove ID — управление должностями\n"
        "/stafflog · /rolehelp — журнал и справка\n"
        "/syshealth — диагностика (технические роли)\n"
        "/reporthelp — регламент поддержки\n\n"
        "🎉 <b>Сообщество</b>\n"
        "/eventcreate НАЗВАНИЕ | ДАТА_С_ЧАСОВЫМ_ПОЯСОМ | ОПИСАНИЕ — создать мероприятие\n"
        "/events — список мероприятий и запись\n"
        "/pollcreate ВОПРОС | ВАРИАНТ 1 | ВАРИАНТ 2 — создать голосование\n"
        "/polls — список голосований\n"
        "/contestcreate НАЗВАНИЕ | ДАТА_С_ЧАСОВЫМ_ПОЯСОМ | ПОБЕДИТЕЛИ | ПРИЗ | silver/gold/diamond — создать конкурс\n"
        "/contests — активные конкурсы\n"
        "/contestdraw ID — подвести итоги конкурса\n"
        "/promocreate КОД БАЛЛЫ КОЛИЧЕСТВО_АКТИВАЦИЙ — создать промокод на баллы\n"
        "/vipcodecreate КОД УРОВЕНЬ ДНИ ЛИМИТ [СРОК_КОДА] — создать VIP-промокод\n"
        "/vipcode КОД — активировать временную VIP-подписку (личный чат)\n"
        "/vipcodes · /vipcodedisable КОД — управление VIP-промокодами\n"
        "/promo КОД — активировать промокод\n"
        "/daily · /points · /leaderboard · /achievements — баллы и достижения\n\n"
        "🎧 <b>Поддержка</b>\n"
        "/support — создать обращение в личном чате\n"
        "/supportqueue — очередь обращений (сотрудники поддержки)\n"
        "/supportreply ID ТЕКСТ — ответить пользователю\n"
        "/supportclose ID — закрыть обращение\n"
        "/stop — отключить рассылки\n"
        "/withdraw_consent — отозвать согласие и удалить запись\n\n"
        "⭐ <b>VIP</b>\n"
        "/vip — магазин VIP Silver / Gold / Diamond\n"
        "/vipstatus — уровень и срок действия\n"
        "/vipperks — возможности уровней\n"
        "/vipprofile — моя VIP-карточка\n"
        "/vipbadge — мой VIP-бейдж\n"
        "/vipname ТЕКСТ — имя в карточке (Gold+)\n"
        "/viptitle ТЕКСТ — титул в карточке (Diamond)\n"
        "/paysupport — помощь по платежам\n\n"
        "🔗 <b>Подключение</b>\n"
        "/connect — подключить текущую группу (только владелец бота)\n\n"
        "<i>Команды модерации работают в подключённых группах. "
        "Для действий с участниками бот должен иметь соответствующие права Telegram. "
        "Доступ к командам определяется ролью, приоритетом и настройками группы.</i>",
        parse_mode="HTML",
    )

async def cmd_menu_callback(callback: CallbackQuery) -> None:
    """Handle moderation menu navigation and owner actions."""
    await callback.answer()
    message = callback.message
    if message is None:
        return
    data = callback.data or ""
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    is_owner = owner_id > 0 and callback.from_user.id == owner_id

    if data == "menu:home":
        panel_access = await user_has_panel_access(callback.from_user.id)
        await message.answer(
            "Главное меню модерации:",
            reply_markup=build_main_keyboard(get_forum_url(), is_owner=is_owner, panel_access=panel_access),
        )
        return
    if data.startswith("menu:"):
        section = data.split(":", 1)[1]
        if section in {"profile", "punish"}:
            set_pending_input(message.chat.id, callback.from_user.id, section)
            prompt = "Отправьте ник пользователя форума для поиска профиля." if section == "profile" else "Отправьте ник пользователя форума для проверки наказания."
            await message.answer(prompt)
        elif section == "stats":
            await send_forum_stats(message)
        else:
            await message.answer("Выберите инструмент модерации:", reply_markup=build_section_keyboard())
        return

    if data == "owner_panel" or data.startswith("owner:"):
        if not is_owner:
            await message.answer("⛔ Панель доступна только владельцу бота.")
            return
        if data == "owner_panel":
            count = await database.registered_chat_count()
            await message.answer(
                owner_summary(owner_id, count),
                parse_mode="HTML",
                reply_markup=build_owner_keyboard(),
            )
            return
        action = data.split(":", 1)[1]
        if action == "vip":
            pool = database._require_pool()
            counts = await pool.fetch(
                """SELECT tier, COUNT(*) AS amount
                   FROM bot_vip_memberships WHERE expires_at > NOW()
                   GROUP BY tier"""
            )
            active_counts = {str(row["tier"]): int(row["amount"]) for row in counts}
            totals = await pool.fetchrow(
                """SELECT COUNT(*) AS payments,
                          COALESCE(SUM(amount), 0) AS stars
                   FROM bot_vip_payments"""
            )
            expired = await pool.fetchval(
                "SELECT COUNT(*) FROM bot_vip_memberships WHERE expires_at <= NOW()"
            )
            lines = [
                "💎 <b>Управление VIP-магазином</b>",
                "",
                "📦 <b>Тарифы и цены сейчас:</b>",
            ]
            for tier, details in TIERS.items():
                price = tier_price(tier)
                price_label = f"{price} ⭐" if price is not None else "не настроена"
                lines.append(
                    f"{details['badge']} {details['name']} — {price_label} "
                    f"· активных: {active_counts.get(tier, 0)}"
                )
            lines.extend([
                "",
                f"👥 Активных подписок: <b>{sum(active_counts.values())}</b>",
                f"⌛ Истекших подписок: <b>{int(expired or 0)}</b>",
                f"🧾 Оплаченных заказов: <b>{int(totals['payments'] or 0)}</b>",
                f"⭐ Получено Stars: <b>{int(totals['stars'] or 0)}</b>",
                "",
                "Цены берутся из настроек Render. Уже купленные подписки не меняются.",
            ])
            keyboard = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="👥 Активные VIP", callback_data="owner:vip:buyers")],
                [InlineKeyboardButton(text="🧾 История платежей", callback_data="owner:vip:sales")],
                [InlineKeyboardButton(text="➕ Выдать / продлить VIP", callback_data="owner:vipadmin:grant")],
                [InlineKeyboardButton(text="➖ Снять VIP", callback_data="owner:vipadmin:revoke")],
                [InlineKeyboardButton(text="📋 Журнал действий", callback_data="owner:vipadmin:audit")],
                [InlineKeyboardButton(text="🔄 Обновить", callback_data="owner:vip")],
                [InlineKeyboardButton(text="⬅️ Панель владельца", callback_data="owner_panel")],
            ])
            await message.answer("\n".join(lines), parse_mode="HTML", reply_markup=keyboard)
            return
        if action in {"vip:buyers", "vip:sales"}:
            pool = database._require_pool()
            if action == "vip:buyers":
                rows = await pool.fetch(
                    """SELECT user_id, tier, expires_at
                       FROM bot_vip_memberships
                       WHERE expires_at > NOW()
                       ORDER BY expires_at DESC LIMIT 20"""
                )
                lines = ["👥 <b>Активные VIP-подписки</b>", ""]
                for row in rows:
                    tier = str(row["tier"])
                    expiry = row["expires_at"].strftime("%d.%m.%Y %H:%M UTC")
                    lines.append(
                        f"• <code>{int(row['user_id'])}</code> — "
                        f"{TIERS[tier]['badge']} {TIERS[tier]['name']} до {expiry}"
                    )
                empty = "Активных подписок пока нет."
            else:
                rows = await pool.fetch(
                    """SELECT user_id, tier, amount, paid_at
                       FROM bot_vip_payments
                       ORDER BY paid_at DESC LIMIT 20"""
                )
                lines = ["🧾 <b>Последние платежи VIP</b>", ""]
                for row in rows:
                    tier = str(row["tier"])
                    paid_at = row["paid_at"].strftime("%d.%m.%Y %H:%M UTC")
                    lines.append(
                        f"• <code>{int(row['user_id'])}</code> — "
                        f"{TIERS[tier]['name']} · {int(row['amount'])} ⭐ · {paid_at}"
                    )
                empty = "Платежей пока нет."
            if not rows:
                lines.append(empty)
            keyboard = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="⬅️ К VIP-магазину", callback_data="owner:vip")],
                [InlineKeyboardButton(text="⬅️ Панель владельца", callback_data="owner_panel")],
            ])
            await message.answer("\n".join(lines), parse_mode="HTML", reply_markup=keyboard)
            return
        if action in {"warn", "mute", "unmute"}:
            if message.chat.type == "private":
                await message.answer(
                    "Откройте панель в подключённой группе и выберите действие там.",
                    reply_markup=build_owner_keyboard(),
                )
            else:
                set_pending_input(message.chat.id, callback.from_user.id, f"mod_{action}")
                await message.answer(
                    "Отправьте Telegram ID участника или ответьте на его сообщение.",
                    reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                        InlineKeyboardButton(text="✖️ Отмена", callback_data="input:cancel")
                    ]]),
                )
            return
        if action in {"summary", "chats"}:
            count = await database.registered_chat_count()
            body = owner_summary(owner_id, count) if action == "summary" else f"👥 Подключено групп: <b>{count}</b>"
            await message.answer(body, parse_mode="HTML", reply_markup=build_owner_keyboard())
        elif action == "myid":
            await message.answer(f"🆔 Ваш Telegram ID: <code>{owner_id}</code>", parse_mode="HTML", reply_markup=build_owner_keyboard())
        elif message.chat.type == "private":
            hints = {
                "settings": "Откройте эту панель в нужной группе, чтобы изменить настройки.",
                "modlog": "Откройте эту панель в нужной группе, чтобы посмотреть журнал.",
                "connect": "Добавьте бота в группу и выполните /connect от имени владельца.",
            }
            await message.answer(hints.get(action, "Это действие доступно в подключённой группе."), reply_markup=build_owner_keyboard())
        elif action == "settings":
            await show_group_settings(message.model_copy(update={"from_user": callback.from_user}), callback.bot, owner_id)
        elif action == "modlog":
            await show_moderation_log(message.model_copy(update={"from_user": callback.from_user}), callback.bot, owner_id)
        elif action == "connect":
            await register_group(message.model_copy(update={"from_user": callback.from_user}), callback.bot, owner_id)
        return

    if data == "input:cancel":
        PENDING_INPUTS.pop((message.chat.id, callback.from_user.id), None)
        await message.answer("Ввод отменён.")


async def lookup_profile_for_message(message: Message) -> tuple[int, dict, str] | None:
    """Fetch a XenForo profile for a command argument."""
    args = (message.text or "").split(maxsplit=1)
    if len(args) < 2 or not args[1].strip():
        return None

    api_key = os.getenv("XF_API_KEY", "").strip()
    if not api_key:
        LOGGER.error("XF_API_KEY is not configured")
        await message.answer("⚠️ Сервис временно недоступен: не настроен API форума.")
        return None

    try:
        forum_url = get_forum_url()
        username = args[1].strip()
        async with aiohttp.ClientSession(timeout=REQUEST_TIMEOUT) as session:
            user_id, profile = await find_forum_user(
                session, forum_url, username, api_key
            )
        if user_id is None or profile is None:
            await message.answer("❌ Пользователь на форуме не найден.")
            return None
        return user_id, profile, forum_url
    except ValueError:
        LOGGER.exception("XF_URL or XenForo response is invalid")
        await message.answer("⚠️ Не удалось получить данные форума. Проверьте настройки.")
    except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
        LOGGER.warning("XenForo API request failed: %s", type(exc).__name__)
        await message.answer("⚠️ Не удалось получить данные форума. Попробуйте позже.")
    except Exception:
        LOGGER.exception("Unexpected error while looking up a forum profile")
        await message.answer("⚠️ Произошла внутренняя ошибка. Попробуйте позже.")
    return None


async def cmd_profile(message: Message) -> None:
    args = (message.text or "").split(maxsplit=1)
    if len(args) < 2 or not args[1].strip():
        await message.answer("Укажите ник игрока: /profile Ник")
        return

    result = await lookup_profile_for_message(message)
    if result is None:
        return
    user_id, profile, forum_url = result
    await message.answer(
        build_profile_message(args[1].strip(), user_id, profile, forum_url),
        parse_mode="HTML",
        disable_web_page_preview=True,
    )


async def cmd_punish(message: Message) -> None:
    args = (message.text or "").split(maxsplit=1)
    if len(args) < 2 or not args[1].strip():
        await message.answer(
            "⚠️ Укажите ник игрока: <code>/punish &lt;ник&gt;</code>",
            parse_mode="HTML",
        )
        return

    result = await lookup_profile_for_message(message)
    if result is None:
        return
    user_id, profile, forum_url = result
    response_text = build_player_message(
        username=str(profile.get("username") or args[1].strip()),
        user_id=user_id,
        is_banned=bool(profile.get("is_banned", False)),
        forum_url=forum_url,
    )
    await message.answer(
        response_text,
        parse_mode="HTML",
        disable_web_page_preview=True,
    )


async def cmd_owner(message: Message) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    if owner_id <= 0 or not message.from_user or message.from_user.id != owner_id:
        await message.answer("⛔ Команда доступна только владельцу бота.")
        return
    chat_count = await database.registered_chat_count()
    await message.answer(owner_summary(owner_id, chat_count), parse_mode="HTML")


async def cmd_myid(message: Message) -> None:
    if message.from_user:
        await message.answer(f"Ваш Telegram ID: <code>{message.from_user.id}</code>", parse_mode="HTML")


async def cmd_chats(message: Message) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    if owner_id <= 0 or not message.from_user or message.from_user.id != owner_id:
        await message.answer("⛔ Команда доступна только владельцу бота.")
        return
    chat_count = await database.registered_chat_count()
    await message.answer(f"Подключено групп: <b>{chat_count}</b>", parse_mode="HTML")


async def group_register_handler(message: Message, bot: Bot) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    if owner_id > 0:
        await register_group(message, bot, owner_id)


async def group_settings_handler(message: Message, bot: Bot) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    if owner_id > 0:
        await show_group_settings(message, bot, owner_id)


async def group_setting_callback(callback: CallbackQuery, bot: Bot) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    if owner_id > 0:
        await apply_setting_callback(callback, bot, owner_id)


async def group_modlog_handler(message: Message, bot: Bot) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    if owner_id > 0:
        await show_moderation_log(message, bot, owner_id)


async def group_join_handler(message: Message, bot: Bot) -> None:
    await handle_new_members(message, bot)


async def group_moderation_handler(message: Message, bot: Bot) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    if owner_id > 0:
        await moderate_message(message, bot, owner_id)


async def group_warn_handler(message: Message, bot: Bot) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    if owner_id > 0:
        await warn_member(message, bot, owner_id)


async def group_mute_handler(message: Message, bot: Bot) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    if owner_id > 0:
        await mute_member(message, bot, owner_id)


async def group_unmute_handler(message: Message, bot: Bot) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    if owner_id > 0:
        await unmute_member(message, bot, owner_id)


async def group_ban_handler(message: Message, bot: Bot) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    if owner_id > 0:
        await ban_member(message, bot, owner_id)


async def group_unban_handler(message: Message, bot: Bot) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    if owner_id > 0:
        await unban_member(message, bot, owner_id)


async def group_kick_handler(message: Message, bot: Bot) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    if owner_id > 0:
        await kick_member(message, bot, owner_id)


async def group_purge_handler(message: Message, bot: Bot) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    if owner_id > 0:
        await purge_messages(message, bot, owner_id)


async def group_warns_handler(message: Message, bot: Bot) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    if owner_id > 0:
        await show_warnings(message, bot, owner_id)


async def group_warnhistory_handler(message: Message, bot: Bot) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    if owner_id > 0:
        await show_warning_history(message, bot, owner_id)


async def group_warnlist_handler(message: Message, bot: Bot) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    if owner_id > 0:
        await show_warning_list(message, bot, owner_id)


async def group_banlist_handler(message: Message, bot: Bot) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    if owner_id > 0:
        await show_ban_list(message, bot, owner_id)


async def group_baninfo_handler(message: Message, bot: Bot) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    if owner_id > 0:
        await show_ban_info(message, bot, owner_id)


async def group_admins_handler(message: Message, bot: Bot) -> None:
    await admins_command(message, bot)


async def group_chatinfo_handler(message: Message, bot: Bot) -> None:
    await chatinfo_command(message, bot)


async def group_rules_handler(message: Message) -> None:
    await rules_command(message)


async def group_setrules_handler(message: Message, bot: Bot) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    await setrules_command(message, bot, owner_id)


async def group_clearwarns_handler(message: Message, bot: Bot) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    if owner_id > 0:
        await clear_warnings(message, bot, owner_id)


async def group_modstats_handler(message: Message, bot: Bot) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    if owner_id > 0:
        await show_moderation_stats(message, bot, owner_id)


async def button_input_handler(message: Message) -> None:
    """Consume requested forum lookup or moderation target input."""
    if not message.from_user or not message.text:
        return
    action = pop_pending_input(message.chat.id, message.from_user.id)
    if not action:
        return
    if action in {"profile", "punish"}:
        synthetic = message.model_copy(update={"text": f"/{action} {message.text.strip()}"})
        await (cmd_profile if action == "profile" else cmd_punish)(synthetic)
        return
    if action in {"mod_warn", "mod_mute", "mod_unmute"}:
        synthetic = message.model_copy(update={"text": message.text.strip()})
        handlers = {
            "mod_warn": group_warn_handler,
            "mod_mute": group_mute_handler,
            "mod_unmute": group_unmute_handler,
        }
        await handlers[action](synthetic, message.bot)


async def advanced_reports_handler(message: Message, bot: Bot) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    await reports_command(message, bot, owner_id)


async def advanced_reportclose_handler(message: Message, bot: Bot) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    await reportclose_command(message, bot, owner_id)


async def advanced_blacklist_handler(message: Message, bot: Bot) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    await blacklist_command(message, bot, owner_id)


async def advanced_nickname_handler(message: Message, bot: Bot) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    await nickname_command(message, bot, owner_id)


async def advanced_role_handler(message: Message, bot: Bot) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    await role_command(message, bot, owner_id)


async def system_staff_handler(message: Message) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    await staff_command(message, owner_id)


async def system_myrole_handler(message: Message) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    await myrole_command(message, owner_id)


async def system_staffinfo_handler(message: Message) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    await staffinfo_command(message, owner_id)


async def system_setrole_handler(message: Message) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    await setrole_command(message, owner_id)


async def system_staffremove_handler(message: Message) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    await staffremove_command(message, owner_id)


async def system_stafflog_handler(message: Message) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    await stafflog_command(message, owner_id)


async def system_rolehelp_handler(message: Message) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    await rolehelp_command(message, owner_id)


async def system_syshealth_handler(message: Message) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    await syshealth_command(message, owner_id)


async def system_reporthelp_handler(message: Message) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    await reporthelp_command(message, owner_id)


async def test_create_handler(message: Message) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    await create_test_command(message, owner_id)


async def test_add_question_handler(message: Message) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    await add_question_command(message, owner_id)


async def test_send_handler(message: Message) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    await send_test_command(message, owner_id)


async def test_results_handler(message: Message) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    await test_results_command(message, owner_id)


async def chat_roles_handler(message: Message) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    await roles_command(message, owner_id)


async def chat_newrole_handler(message: Message) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    await newrole_command(message, owner_id)


async def chat_delrole_handler(message: Message) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    await delrole_command(message, owner_id)


async def chat_setrole_handler(message: Message) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    await set_chat_role_command(message, owner_id)


async def chat_removerole_handler(message: Message) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    await remove_chat_role_command(message, owner_id)


async def chat_editcmd_handler(message: Message) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    await editcmd_command(message, owner_id)


async def chat_cmdperms_handler(message: Message) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    await command_permissions_command(message, owner_id)


async def chat_rolelog_handler(message: Message) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    await rolelog_command(message, owner_id)


async def chat_gm_handler(message: Message) -> None:
    owner_id = int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0")
    await gm_command(message, owner_id)


async def unavailable_command_handler(message: Message) -> None:
    """Reply once when a slash command has no registered handler."""
    if not message.text or not message.text.lstrip().startswith("/"):
        return
    command = message.text.lstrip().split(maxsplit=1)[0].split("@", 1)[0]
    await message.answer(
        "❔ <b>Команда не найдена в базе ZENTRIX</b>\n\n"
        f"Команда <code>{escape(command)}</code> не зарегистрирована.\n"
        "Проверьте написание или откройте список доступных команд: /commands.",
        parse_mode="HTML",
    )


def create_dispatcher() -> Dispatcher:
    """Configure the moderation-first Telegram dispatcher."""
    dispatcher = Dispatcher()
    dispatcher.message.outer_middleware(ChatActivityMiddleware())
    register_support_bot(dispatcher)
    register_privacy_broadcast_handlers(dispatcher)
    register_vip_handlers(dispatcher)
    register_vip_admin_handlers(dispatcher)
    register_vip_promocode_handlers(dispatcher)
    register_staff_application_handlers(dispatcher, int(os.getenv("OWNER_TELEGRAM_ID", "0") or "0"))
    register_events_poll_handlers(dispatcher)
    register_community_rewards_handlers(dispatcher)
    register_community_owner_handlers(dispatcher)
    dispatcher.message.register(cmd_start, Command("start"))
    dispatcher.message.register(cmd_help, Command("help"))
    dispatcher.message.register(commands_command, Command("commands"))
    dispatcher.message.register(roleinfo_command, Command("roleinfo"))
    dispatcher.message.register(mypermissions_command, Command("mypermissions"))
    dispatcher.message.register(commandinfo_command, Command("commandinfo"))
    dispatcher.message.register(cmd_profile, Command("profile"))
    dispatcher.message.register(cmd_punish, Command("punish"))
    dispatcher.message.register(user_stats_command, Command("stats"))
    dispatcher.message.register(send_forum_stats, Command("forumstats"))
    dispatcher.message.register(ping_command, lambda message: bool(message.text and message.text.split("@", 1)[0].strip().lower() == "/ping"))
    dispatcher.message.register(cmd_owner, Command("owner"))
    dispatcher.message.register(cmd_myid, Command("myid"))
    dispatcher.message.register(cmd_chats, Command("chats"))
    dispatcher.message.register(group_register_handler, Command("connect"))
    dispatcher.message.register(group_settings_handler, Command("settings"))
    dispatcher.message.register(group_modlog_handler, Command("modlog"))
    dispatcher.message.register(group_warn_handler, Command("warn"))
    dispatcher.message.register(group_mute_handler, Command("mute"))
    dispatcher.message.register(group_unmute_handler, Command("unmute"))
    dispatcher.message.register(group_ban_handler, Command("ban"))
    dispatcher.message.register(group_unban_handler, Command("unban"))
    dispatcher.message.register(group_kick_handler, Command("kick"))
    dispatcher.message.register(group_purge_handler, Command("purge"))
    dispatcher.message.register(group_warns_handler, Command("warns"))
    dispatcher.message.register(group_warnhistory_handler, Command("warnhistory"))
    dispatcher.message.register(group_warnlist_handler, Command("warnlist"))
    dispatcher.message.register(group_banlist_handler, Command("banlist"))
    dispatcher.message.register(group_baninfo_handler, Command("baninfo"))
    dispatcher.message.register(group_admins_handler, Command("admins"))
    dispatcher.message.register(group_chatinfo_handler, Command("chatinfo"))
    dispatcher.message.register(group_rules_handler, Command("rules"))
    dispatcher.message.register(group_setrules_handler, Command("setrules"))
    dispatcher.message.register(group_admins_handler, lambda message: bool(message.text and message.text.lower().strip() == "!admins"))
    dispatcher.message.register(group_chatinfo_handler, lambda message: bool(message.text and message.text.lower().strip() == "!chatinfo"))
    dispatcher.message.register(group_rules_handler, lambda message: bool(message.text and message.text.lower().strip() == "!rules"))
    dispatcher.message.register(group_setrules_handler, lambda message: bool(message.text and message.text.lower().startswith("!setrules ")))
    dispatcher.message.register(group_warnhistory_handler, lambda message: bool(message.text and message.text.lower().startswith("!warnhistory")))
    dispatcher.message.register(group_warnlist_handler, lambda message: bool(message.text and message.text.lower().strip() == "!warnlist"))
    dispatcher.message.register(group_banlist_handler, lambda message: bool(message.text and message.text.lower().strip() == "!banlist"))
    dispatcher.message.register(group_baninfo_handler, lambda message: bool(message.text and message.text.lower().startswith("!baninfo")))
    dispatcher.message.register(group_clearwarns_handler, Command("clearwarns"))
    dispatcher.message.register(group_modstats_handler, Command("modstats"))
    dispatcher.message.register(group_warn_handler, lambda message: bool(message.text and message.text.startswith("!warn ")))
    dispatcher.message.register(group_warns_handler, lambda message: bool(message.text and message.text.startswith("!warns ")))
    dispatcher.message.register(group_clearwarns_handler, lambda message: bool(message.text and message.text.startswith("!clearwarns ")))
    dispatcher.message.register(group_mute_handler, lambda message: bool(message.text and message.text.startswith("!mute ")))
    dispatcher.message.register(group_unmute_handler, lambda message: bool(message.text and message.text.startswith("!unmute ")))
    dispatcher.message.register(group_ban_handler, lambda message: bool(message.text and message.text.startswith("!ban ")))
    dispatcher.message.register(group_unban_handler, lambda message: bool(message.text and message.text.startswith("!unban ")))
    dispatcher.message.register(group_kick_handler, lambda message: bool(message.text and message.text.startswith("!kick ")))
    dispatcher.message.register(group_purge_handler, lambda message: bool(message.text and message.text.startswith("!purge ")))
    dispatcher.message.register(group_modstats_handler, lambda message: bool(message.text and message.text.startswith("!modstats ")))
    dispatcher.message.register(report_command, Command("report"))
    dispatcher.message.register(advanced_reports_handler, Command("reports"))
    dispatcher.message.register(advanced_reportclose_handler, Command("reportclose"))
    dispatcher.message.register(advanced_blacklist_handler, Command("blacklist"))
    dispatcher.message.register(advanced_nickname_handler, Command("nick"))
    dispatcher.message.register(advanced_role_handler, Command("role"))
    dispatcher.message.register(system_staff_handler, Command("staff"))
    dispatcher.message.register(system_staff_handler, Command("stafflist"))
    dispatcher.message.register(system_myrole_handler, Command("myrole"))
    dispatcher.message.register(system_staffinfo_handler, Command("staffinfo"))
    dispatcher.message.register(system_setrole_handler, Command("setrole"))
    dispatcher.message.register(system_staffremove_handler, Command("staffremove"))
    dispatcher.message.register(system_stafflog_handler, Command("stafflog"))
    dispatcher.message.register(system_stafflog_handler, Command("staffhistory"))
    dispatcher.message.register(system_rolehelp_handler, Command("rolehelp"))
    dispatcher.message.register(system_syshealth_handler, Command("syshealth"))
    dispatcher.message.register(system_syshealth_handler, Command("health"))
    dispatcher.message.register(system_reporthelp_handler, Command("reporthelp"))
    dispatcher.message.register(test_create_handler, Command("createtest"))
    dispatcher.message.register(test_add_question_handler, Command("testadd"))
    dispatcher.message.register(test_send_handler, Command("sendtest"))
    dispatcher.message.register(test_results_handler, Command("testresults"))
    dispatcher.message.register(chat_roles_handler, Command("roles"))
    dispatcher.message.register(chat_newrole_handler, Command("newrole"))
    dispatcher.message.register(chat_delrole_handler, Command("delrole"))
    dispatcher.message.register(chat_setrole_handler, Command("chatrole"))
    dispatcher.message.register(chat_removerole_handler, Command("removerole"))
    dispatcher.message.register(chat_editcmd_handler, Command("editcmd"))
    dispatcher.message.register(chat_cmdperms_handler, Command("cmdperms"))
    dispatcher.message.register(chat_rolelog_handler, Command("rolelog"))
    dispatcher.message.register(chat_rolelog_handler, lambda message: bool(message.text and message.text.strip().lower() == "!rolelog"))
    dispatcher.message.register(chat_cmdperms_handler, Command("permissions"))
    dispatcher.message.register(chat_roles_handler, Command("rolelist"))
    dispatcher.message.register(chat_setrole_handler, Command("giverole"))
    dispatcher.message.register(chat_roles_handler, lambda message: bool(message.text and message.text.strip().lower() == "!rolelist"))
    dispatcher.message.register(chat_cmdperms_handler, lambda message: bool(message.text and message.text.strip().lower() == "!permissions"))
    dispatcher.message.register(chat_setrole_handler, lambda message: bool(message.text and message.text.startswith(("!giverole ", "!setrole "))))
    dispatcher.message.register(chat_cmdperms_handler, lambda message: bool(message.text and message.text.strip() == "!cmdperms"))
    dispatcher.message.register(chat_gm_handler, Command("gm"))
    dispatcher.message.register(chat_roles_handler, lambda message: bool(message.text and message.text.strip() == "!roles"))
    dispatcher.message.register(chat_newrole_handler, lambda message: bool(message.text and message.text.startswith("!newrole ")))
    dispatcher.message.register(chat_delrole_handler, lambda message: bool(message.text and message.text.startswith("!delrole ")))
    dispatcher.message.register(chat_setrole_handler, lambda message: bool(message.text and message.text.startswith("!setrole ")))
    dispatcher.message.register(chat_removerole_handler, lambda message: bool(message.text and message.text.startswith("!removerole ")))
    dispatcher.message.register(chat_editcmd_handler, lambda message: bool(message.text and message.text.startswith("!editcmd ")))
    dispatcher.message.register(chat_gm_handler, lambda message: bool(message.text and message.text.startswith("!gm ")))
    dispatcher.message.register(chat_setrole_handler, lambda message: bool(message.text and message.text.startswith("+role ")))
    dispatcher.message.register(chat_removerole_handler, lambda message: bool(message.text and message.text.startswith("-role ")))
    dispatcher.callback_query.register(test_answer_callback, F.data.startswith("testq:"))
    dispatcher.message.register(button_input_handler, lambda message: bool(message.from_user and has_pending_input(message.chat.id, message.from_user.id)))
    dispatcher.message.register(group_join_handler, F.new_chat_members)
    # Catch unknown slash commands before the catch-all moderation message handler.
    dispatcher.message.register(unavailable_command_handler, lambda message: bool(message.text and message.text.lstrip().startswith("/")))
    dispatcher.message.register(group_moderation_handler)
    dispatcher.callback_query.register(cmd_menu_callback, F.data == "owner_panel")
    dispatcher.callback_query.register(cmd_menu_callback, F.data.startswith("menu:"))
    dispatcher.callback_query.register(cmd_menu_callback, F.data.startswith("owner:"))
    dispatcher.callback_query.register(cmd_menu_callback, F.data == "input:cancel")
    dispatcher.callback_query.register(group_setting_callback, F.data.startswith("cfg:"))
    return dispatcher


async def main() -> None:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is missing from the environment")

    try:
        port = get_port()
        forum_url = get_forum_url()
    except ValueError as exc:
        raise RuntimeError(f"Invalid application configuration: {exc}") from exc

    LOGGER.info("Using XenForo installation at %s", forum_url)
    bot = Bot(token=token)
    bot.session.middleware(PrivateChatMessageCleanup())
    dispatcher = create_dispatcher()
    runner: web.AppRunner | None = None
    polling_lock_connection: asyncpg.Connection | None = None
    contest_cleanup_task: asyncio.Task | None = None

    try:
        await database.connect()
        await ensure_privacy_schema()
        await ensure_vip_schema()
        await ensure_vip_admin_schema()
        await ensure_vip_promocode_schema()
        await ensure_staff_applications_schema()
        await ensure_events_schema()
        await ensure_community_rewards_schema()
        await ensure_support_schema()
        await ensure_community_content_schema()
        LOGGER.info("PostgreSQL connection established; support schema ready")
        runner = await start_web_server(port, bot)
        polling_lock_connection = await acquire_telegram_polling_lock()
        contest_cleanup_task = asyncio.create_task(expired_contest_cleanup_loop(bot))
        await bot.delete_webhook(drop_pending_updates=True)
        try:
            await bot.set_my_commands([
            BotCommand(command="start", description="Открыть главное меню"),
            BotCommand(command="stop", description="Отписаться от рассылки"),
            BotCommand(command="withdraw_consent", description="Отозвать согласие и удалить запись"),
            BotCommand(command="broadcast", description="Создать рассылку (владелец)"),
            BotCommand(command="vip", description="Магазин VIP за Stars"),
            BotCommand(command="vipstatus", description="Статус и срок VIP"),
            BotCommand(command="vipperks", description="Возможности VIP-уровней"),
            BotCommand(command="vipprofile", description="Моя VIP-карточка"),
            BotCommand(command="vipbadge", description="Мой VIP-бейдж"),
            BotCommand(command="vipname", description="Имя в VIP-карточке (Gold+)"),
            BotCommand(command="viptitle", description="Титул в VIP-карточке (Diamond)"),
            BotCommand(command="paysupport", description="Помощь по платежам"),
            BotCommand(command="eventcreate", description="Создать мероприятие (владелец)"),
            BotCommand(command="events", description="Список мероприятий и запись"),
            BotCommand(command="pollcreate", description="Создать голосование (владелец)"),
            BotCommand(command="polls", description="Список голосований"),
            BotCommand(command="contestcreate", description="Создать бесплатный конкурс (владелец)"),
            BotCommand(command="contests", description="Список конкурсов"),
            BotCommand(command="contestdraw", description="Подвести итоги конкурса (владелец)"),
            BotCommand(command="promocreate", description="Создать промокод на баллы"),
            BotCommand(command="vipcodecreate", description="Создать VIP-промокод (владелец)"),
            BotCommand(command="vipcode", description="Активировать VIP-промокод"),
            BotCommand(command="vipcodes", description="Список VIP-промокодов (владелец)"),
            BotCommand(command="vipcodedisable", description="Отключить VIP-промокод"),
            BotCommand(command="staffroles", description="Список должностей ZENTRIX"),
            BotCommand(command="apply", description="Подать заявку в команду"),
            BotCommand(command="applications", description="Очередь заявок (персонал)"),
            BotCommand(command="applicationapprove", description="Одобрить заявку (персонал)"),
            BotCommand(command="applicationreject", description="Отклонить заявку (персонал)"),
            BotCommand(command="promo", description="Активировать промокод"),
            BotCommand(command="daily", description="Ежедневная награда"),
            BotCommand(command="points", description="Баланс баллов"),
            BotCommand(command="leaderboard", description="Рейтинг сообщества"),
            BotCommand(command="achievements", description="Мои достижения"),
            BotCommand(command="help", description="Общая справка"),
            BotCommand(command="commands", description="Команды вашей роли"),
            BotCommand(command="roleinfo", description="Информация о должности"),
            BotCommand(command="mypermissions", description="Мои системные права"),
            BotCommand(command="commandinfo", description="Справка по команде"),
            BotCommand(command="profile", description="Профиль форума"),
            BotCommand(command="punish", description="Проверить наказание"),
            BotCommand(command="stats", description="Статистика участника группы"),
            BotCommand(command="forumstats", description="Статистика форума"),
            BotCommand(command="ping", description="Проверить работу бота"),
            BotCommand(command="connect", description="Подключить группу"),
            BotCommand(command="settings", description="Настройки модерации"),
            BotCommand(command="modlog", description="Журнал модерации"),
            BotCommand(command="modstats", description="Статистика модерации"),
            BotCommand(command="report", description="Отправить жалобу"),
            BotCommand(command="reports", description="Очередь жалоб"),
            BotCommand(command="reportclose", description="Закрыть жалобу"),
            BotCommand(command="blacklist", description="Общий чёрный список"),
            BotCommand(command="nick", description="Никнеймы группы"),
            BotCommand(command="role", description="Роли модерации"),
            BotCommand(command="myrole", description="Моя системная должность"),
            BotCommand(command="staff", description="Состав системной команды"),
            BotCommand(command="stafflist", description="Список персонала"),
            BotCommand(command="staffinfo", description="Карточка сотрудника"),
            BotCommand(command="setrole", description="Назначить системную должность"),
            BotCommand(command="staffremove", description="Снять системную должность"),
            BotCommand(command="stafflog", description="Журнал назначений"),
            BotCommand(command="staffhistory", description="История персонала"),
            BotCommand(command="rolehelp", description="Справка по должностям"),
            BotCommand(command="syshealth", description="Техническая диагностика"),
            BotCommand(command="health", description="Проверить состояние системы"),
            BotCommand(command="reporthelp", description="Регламент обработки жалоб"),
            BotCommand(command="support", description="Открыть службу поддержки"),
            BotCommand(command="supportqueue", description="Очередь обращений поддержки"),
            BotCommand(command="supportreply", description="Ответить на обращение"),
            BotCommand(command="supportclose", description="Закрыть обращение"),
            BotCommand(command="createtest", description="Создать тест (системная команда 80+)"),
            BotCommand(command="testadd", description="Добавить вопрос в тест"),
            BotCommand(command="sendtest", description="Выдать тест пользователю"),
            BotCommand(command="testresults", description="Результаты теста"),
            BotCommand(command="roles", description="Роли этой группы"),
            BotCommand(command="newrole", description="Создать роль группы"),
            BotCommand(command="delrole", description="Удалить роль группы"),
            BotCommand(command="chatrole", description="Назначить роль участнику"),
            BotCommand(command="removerole", description="Снять роль участника"),
            BotCommand(command="editcmd", description="Изменить порог команды"),
            BotCommand(command="cmdperms", description="Показать права команд"),
            BotCommand(command="rolelog", description="История изменений ролей"),
            BotCommand(command="gm", description="Управление иммунитетом"),
            BotCommand(command="warn", description="Выдать предупреждение"),
            BotCommand(command="warns", description="Проверить предупреждения"),
            BotCommand(command="warnhistory", description="История предупреждений"),
            BotCommand(command="warnlist", description="Список с предупреждениями"),
            BotCommand(command="banlist", description="Список блокировок из журнала"),
            BotCommand(command="baninfo", description="Информация о блокировке"),
            BotCommand(command="admins", description="Администраторы группы"),
            BotCommand(command="chatinfo", description="Информация о группе"),
            BotCommand(command="rules", description="Правила группы"),
            BotCommand(command="setrules", description="Установить правила группы"),
            BotCommand(command="clearwarns", description="Сбросить предупреждения"),
            BotCommand(command="mute", description="Ограничить на 10 минут"),
            BotCommand(command="unmute", description="Снять ограничение"),
            BotCommand(command="ban", description="Заблокировать участника"),
            BotCommand(command="unban", description="Снять блокировку"),
            BotCommand(command="kick", description="Исключить участника"),
            BotCommand(command="purge", description="Очистить сообщения"),
            ])
        except TelegramBadRequest:
            LOGGER.exception("Telegram rejected the bot command menu; continuing startup")
        await dispatcher.start_polling(bot)
    finally:
        if contest_cleanup_task is not None:
            contest_cleanup_task.cancel()
            try:
                await contest_cleanup_task
            except asyncio.CancelledError:
                pass
        if runner is not None:
            await runner.cleanup()
        if polling_lock_connection is not None:
            await polling_lock_connection.close()
            LOGGER.info("Telegram polling advisory lock released")
        await database.close()
        await bot.session.close()


if __name__ == "__main__":
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        LOGGER.info("Application stopped")
