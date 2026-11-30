"""Public ZENTRIX catalogue and editorial content APIs."""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import time
from urllib.parse import urlparse

from aiohttp import web

from database import database
from telegraph_api import TelegraphAPIError, publish_telegraph_page

MAX_TITLE = 120
MAX_DESCRIPTION = 6000
MAX_ARTICLE_BODY = 30000
MAX_ORDER_NOTE = 1000
TELEGRAM_HANDLE_RE = re.compile(r"^[A-Za-z0-9_]{5,32}$")
ORDER_STATUSES = {"new", "processing", "completed", "cancelled"}
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,79}$")


def _text(value: object, limit: int, *, required: bool = False) -> str:
    if not isinstance(value, str):
        raise ValueError("Ожидался текст.")
    value = value.strip()
    if len(value) > limit or (required and not value):
        raise ValueError("Проверьте длину и заполнение текстового поля.")
    return value


def _safe_url(value: object, *, required: bool = False) -> str:
    value = _text(value, 500, required=required)
    if not value:
        return ""
    parsed = urlparse(value)
    if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password:
        raise ValueError("Ссылка должна начинаться с https://.")
    return value


def _slug(value: object) -> str:
    slug = _text(value, 80, required=True).lower()
    if not SLUG_RE.fullmatch(slug):
        raise ValueError("URL-адрес должен содержать 2–80 символов: латинские буквы, цифры и дефисы.")
    return slug


def _panel_user(request: web.Request) -> int | None:
    token = request.cookies.get("panel_session", "")
    secret = os.getenv("PANEL_SESSION_SECRET", "").strip()
    if len(secret) < 32:
        return None
    try:
        user_text, expiry_text, signature = token.split(".", 2)
        payload = f"{user_text}.{expiry_text}"
        expected = hmac.new(secret.encode("utf-8"), payload.encode("ascii"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, signature) or int(expiry_text) < int(time.time()):
            return None
        user_id = int(user_text)
    except (ValueError, UnicodeError):
        return None
    return user_id if user_id > 0 else None


def _public_origin_allowed(request: web.Request) -> bool:
    origin = request.headers.get("Origin", "").rstrip("/")
    allowed = {
        os.getenv("PUBLIC_SITE_ORIGIN", "https://f-rum-bot-info.onrender.com").strip().rstrip("/"),
        os.getenv("PANEL_ORIGIN", "").strip().rstrip("/"),
    }
    return not origin or origin in allowed


def _admin_user(request: web.Request) -> int:
    origin = request.headers.get("Origin", "").rstrip("/")
    panel_origin = os.getenv("PANEL_ORIGIN", "").strip().rstrip("/")
    if not panel_origin or origin != panel_origin:
        raise web.HTTPForbidden(text="Недопустимый источник запроса.")
    user_id = _panel_user(request)
    if user_id is None:
        raise web.HTTPUnauthorized(text="Требуется авторизация.")
    owner_raw = os.getenv("OWNER_TELEGRAM_ID", "").strip()
    if not owner_raw.isdigit() or user_id != int(owner_raw):
        raise web.HTTPForbidden(text="Управление магазином и статьями доступно только директору проекта.")
    return user_id


def _json_error(message: str, status: int = 400) -> web.Response:
    return web.json_response({"error": message}, status=status)


async def ensure_community_content_schema() -> None:
    pool = database._require_pool()
    await pool.execute("""
        CREATE TABLE IF NOT EXISTS zentrix_products (
            id BIGSERIAL PRIMARY KEY,
            slug TEXT NOT NULL UNIQUE,
            title TEXT NOT NULL CHECK (char_length(title) BETWEEN 1 AND 120),
            category TEXT NOT NULL DEFAULT '' CHECK (char_length(category) <= 80),
            description TEXT NOT NULL DEFAULT '' CHECK (char_length(description) <= 6000),
            price_label TEXT NOT NULL DEFAULT '' CHECK (char_length(price_label) <= 80),
            image_url TEXT NOT NULL DEFAULT '' CHECK (char_length(image_url) <= 500),
            is_active BOOLEAN NOT NULL DEFAULT TRUE,
            sort_order INTEGER NOT NULL DEFAULT 0,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE INDEX IF NOT EXISTS zentrix_products_public_idx
            ON zentrix_products(is_active, sort_order, created_at DESC);
        CREATE TABLE IF NOT EXISTS zentrix_articles (
            id BIGSERIAL PRIMARY KEY,
            slug TEXT NOT NULL UNIQUE,
            title TEXT NOT NULL CHECK (char_length(title) BETWEEN 1 AND 120),
            excerpt TEXT NOT NULL DEFAULT '' CHECK (char_length(excerpt) <= 500),
            body TEXT NOT NULL DEFAULT '' CHECK (char_length(body) <= 30000),
            category TEXT NOT NULL DEFAULT '' CHECK (char_length(category) <= 80),
            cover_url TEXT NOT NULL DEFAULT '' CHECK (char_length(cover_url) <= 500),
            status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','published','archived')),
            author_id BIGINT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            published_at TIMESTAMPTZ,
            telegraph_path TEXT NOT NULL DEFAULT '',
            telegraph_url TEXT NOT NULL DEFAULT ''
        );
        ALTER TABLE zentrix_articles ADD COLUMN IF NOT EXISTS telegraph_path TEXT NOT NULL DEFAULT '';
        ALTER TABLE zentrix_articles ADD COLUMN IF NOT EXISTS telegraph_url TEXT NOT NULL DEFAULT '';
        CREATE INDEX IF NOT EXISTS zentrix_articles_public_idx
            ON zentrix_articles(status, published_at DESC);
        CREATE TABLE IF NOT EXISTS zentrix_orders (
            id BIGSERIAL PRIMARY KEY,
            product_id BIGINT NOT NULL REFERENCES zentrix_products(id) ON DELETE RESTRICT,
            product_title TEXT NOT NULL CHECK (char_length(product_title) BETWEEN 1 AND 120),
            telegram_username TEXT NOT NULL CHECK (char_length(telegram_username) BETWEEN 6 AND 33),
            note TEXT NOT NULL DEFAULT '' CHECK (char_length(note) <= 1000),
            status TEXT NOT NULL DEFAULT 'new' CHECK (status IN ('new','processing','completed','cancelled')),
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE INDEX IF NOT EXISTS zentrix_orders_status_idx
            ON zentrix_orders(status, created_at DESC);
        CREATE INDEX IF NOT EXISTS zentrix_orders_contact_idx
            ON zentrix_orders(telegram_username, created_at DESC);
    """)


async def public_products(request: web.Request) -> web.Response:
    if not _public_origin_allowed(request):
        raise web.HTTPForbidden(text="Недопустимый источник запроса.")
    pool = database._require_pool()
    rows = await pool.fetch(
        """SELECT id,slug,title,category,description,price_label,image_url
           FROM zentrix_products WHERE is_active=TRUE
           ORDER BY sort_order ASC, created_at DESC LIMIT 200"""
    )
    return web.json_response({"products": [dict(row) for row in rows]})


async def public_articles(request: web.Request) -> web.Response:
    if not _public_origin_allowed(request):
        raise web.HTTPForbidden(text="Недопустимый источник запроса.")
    pool = database._require_pool()
    rows = await pool.fetch(
        """SELECT slug,title,excerpt,category,cover_url,published_at
           FROM zentrix_articles WHERE status='published'
           ORDER BY published_at DESC NULLS LAST LIMIT 100"""
    )
    return web.json_response({"articles": [
        {**dict(row), "published_at": row["published_at"].isoformat() if row["published_at"] else None}
        for row in rows
    ]})


async def public_article_detail(request: web.Request) -> web.Response:
    if not _public_origin_allowed(request):
        raise web.HTTPForbidden(text="Недопустимый источник запроса.")
    pool = database._require_pool()
    row = await pool.fetchrow(
        """SELECT slug,title,excerpt,body,category,cover_url,published_at
           FROM zentrix_articles WHERE slug=$1 AND status='published'""",
        request.match_info["slug"],
    )
    if row is None:
        raise web.HTTPNotFound(text="Статья не найдена.")
    payload = dict(row)
    payload["published_at"] = row["published_at"].isoformat() if row["published_at"] else None
    return web.json_response({"article": payload})


async def admin_products_list(request: web.Request) -> web.Response:
    _admin_user(request)
    pool = database._require_pool()
    rows = await pool.fetch("SELECT * FROM zentrix_products ORDER BY sort_order, created_at DESC LIMIT 300")
    products = []
    for row in rows:
        item = dict(row)
        item["created_at"] = row["created_at"].isoformat()
        item["updated_at"] = row["updated_at"].isoformat()
        products.append(item)
    return web.json_response({"products": products})


async def admin_product_create(request: web.Request) -> web.Response:
    _admin_user(request)
    try:
        data = await request.json()
        if not isinstance(data, dict):
            raise ValueError("Некорректные данные.")
        slug = _slug(data.get("slug"))
        title = _text(data.get("title"), MAX_TITLE, required=True)
        category = _text(data.get("category", ""), 80)
        description = _text(data.get("description", ""), MAX_DESCRIPTION)
        price_label = _text(data.get("price_label", ""), 80)
        image_url = _safe_url(data.get("image_url", ""))
        sort_order = int(data.get("sort_order", 0))
        if not -10000 <= sort_order <= 10000:
            raise ValueError("Некорректный порядок сортировки.")
    except (ValueError, TypeError) as exc:
        return _json_error(str(exc))
    pool = database._require_pool()
    try:
        row = await pool.fetchrow(
            """INSERT INTO zentrix_products(slug,title,category,description,price_label,image_url,sort_order)
               VALUES($1,$2,$3,$4,$5,$6,$7) RETURNING id,slug,title""",
            slug,title,category,description,price_label,image_url,sort_order,
        )
    except Exception as exc:
        if "unique" in str(exc).lower():
            return _json_error("Такой URL товара уже существует.", 409)
        raise
    return web.json_response({"product": dict(row)}, status=201)


async def admin_product_update(request: web.Request) -> web.Response:
    _admin_user(request)
    try:
        product_id = int(request.match_info["product_id"])
        data = await request.json()
        if product_id <= 0 or not isinstance(data, dict):
            raise ValueError("Некорректные данные.")
        slug = _slug(data.get("slug"))
        title = _text(data.get("title"), MAX_TITLE, required=True)
        category = _text(data.get("category", ""), 80)
        description = _text(data.get("description", ""), MAX_DESCRIPTION)
        price_label = _text(data.get("price_label", ""), 80)
        image_url = _safe_url(data.get("image_url", ""))
        sort_order = int(data.get("sort_order", 0))
        is_active = data.get("is_active", True)
        if not isinstance(is_active, bool) or not -10000 <= sort_order <= 10000:
            raise ValueError("Некорректные параметры товара.")
    except (ValueError, TypeError) as exc:
        return _json_error(str(exc))
    pool = database._require_pool()
    try:
        row = await pool.fetchrow(
            """UPDATE zentrix_products SET slug=$2,title=$3,category=$4,description=$5,
               price_label=$6,image_url=$7,sort_order=$8,is_active=$9,updated_at=NOW()
               WHERE id=$1 RETURNING id,slug,title,is_active""",
            product_id,slug,title,category,description,price_label,image_url,sort_order,is_active,
        )
    except Exception as exc:
        if "unique" in str(exc).lower():
            return _json_error("Такой URL товара уже существует.", 409)
        raise
    if row is None:
        raise web.HTTPNotFound(text="Товар не найден.")
    return web.json_response({"product": dict(row)})


async def admin_articles_list(request: web.Request) -> web.Response:
    _admin_user(request)
    pool = database._require_pool()
    rows = await pool.fetch(
        "SELECT id,slug,title,excerpt,body,category,cover_url,status,created_at,updated_at,published_at,telegraph_path,telegraph_url FROM zentrix_articles ORDER BY updated_at DESC LIMIT 300"
    )
    return web.json_response({"articles": [
        {**dict(row),
         "created_at": row["created_at"].isoformat(),
         "updated_at": row["updated_at"].isoformat(),
         "published_at": row["published_at"].isoformat() if row["published_at"] else None}
        for row in rows
    ]})


async def admin_article_create(request: web.Request) -> web.Response:
    user_id = _admin_user(request)
    try:
        data = await request.json()
        if not isinstance(data, dict):
            raise ValueError("Некорректные данные.")
        slug = _slug(data.get("slug"))
        title = _text(data.get("title"), MAX_TITLE, required=True)
        excerpt = _text(data.get("excerpt", ""), 500)
        body = _text(data.get("body", ""), MAX_ARTICLE_BODY)
        category = _text(data.get("category", ""), 80)
        cover_url = _safe_url(data.get("cover_url", ""))
    except (ValueError, TypeError) as exc:
        return _json_error(str(exc))
    pool = database._require_pool()
    try:
        row = await pool.fetchrow(
            """INSERT INTO zentrix_articles(slug,title,excerpt,body,category,cover_url,author_id)
               VALUES($1,$2,$3,$4,$5,$6,$7) RETURNING id,slug,title,status""",
            slug,title,excerpt,body,category,cover_url,user_id,
        )
    except Exception as exc:
        if "unique" in str(exc).lower():
            return _json_error("Такой URL статьи уже существует.", 409)
        raise
    return web.json_response({"article": dict(row)}, status=201)


async def admin_article_update(request: web.Request) -> web.Response:
    _admin_user(request)
    try:
        article_id = int(request.match_info["article_id"])
        data = await request.json()
        if article_id <= 0 or not isinstance(data, dict):
            raise ValueError("Некорректные данные.")
        slug = _slug(data.get("slug"))
        title = _text(data.get("title"), MAX_TITLE, required=True)
        excerpt = _text(data.get("excerpt", ""), 500)
        body = _text(data.get("body", ""), MAX_ARTICLE_BODY, required=True)
        category = _text(data.get("category", ""), 80)
        cover_url = _safe_url(data.get("cover_url", ""))
    except (ValueError, TypeError) as exc:
        return _json_error(str(exc))
    pool = database._require_pool()
    try:
        row = await pool.fetchrow(
            """UPDATE zentrix_articles SET slug=$2,title=$3,excerpt=$4,body=$5,
               category=$6,cover_url=$7,updated_at=NOW()
               WHERE id=$1 RETURNING id,slug,title,status""",
            article_id,slug,title,excerpt,body,category,cover_url,
        )
    except Exception as exc:
        if "unique" in str(exc).lower():
            return _json_error("Такой URL статьи уже существует.", 409)
        raise
    if row is None:
        raise web.HTTPNotFound(text="Статья не найдена.")
    return web.json_response({"article": dict(row)})


async def admin_article_publish(request: web.Request) -> web.Response:
    _admin_user(request)
    try:
        article_id = int(request.match_info["article_id"])
    except ValueError:
        raise web.HTTPBadRequest(text="Некорректный ID статьи.")
    pool = database._require_pool()
    row = await pool.fetchrow(
        """UPDATE zentrix_articles SET status='published',
           published_at=COALESCE(published_at,NOW()),updated_at=NOW()
           WHERE id=$1 AND char_length(body)>0 RETURNING id,slug,title,status,published_at""",
        article_id,
    )
    if row is None:
        raise web.HTTPNotFound(text="Статья не найдена или у неё пустой текст.")
    result = dict(row)
    result["published_at"] = row["published_at"].isoformat()
    return web.json_response({"article": result})


async def admin_article_telegraph_publish(request: web.Request) -> web.Response:
    _admin_user(request)
    try:
        article_id = int(request.match_info["article_id"])
    except ValueError:
        raise web.HTTPBadRequest(text="Некорректный ID статьи.")

    access_token = os.getenv("TELEGRAPH_ACCESS_TOKEN", "").strip()
    if not access_token:
        return _json_error("Интеграция Telegraph не настроена: добавьте TELEGRAPH_ACCESS_TOKEN в Render.", 503)

    pool = database._require_pool()
    article = await pool.fetchrow(
        """SELECT id,title,excerpt,body,cover_url,telegraph_path
           FROM zentrix_articles WHERE id=$1""",
        article_id,
    )
    if article is None:
        raise web.HTTPNotFound(text="Статья не найдена.")
    try:
        page = await publish_telegraph_page(
            access_token, article["title"], article["body"],
            excerpt=article["excerpt"], cover_url=article["cover_url"],
            page_path=article["telegraph_path"] or None,
        )
    except ValueError as exc:
        return _json_error(str(exc))
    except TelegraphAPIError as exc:
        return _json_error(str(exc), 502)

    await pool.execute(
        """UPDATE zentrix_articles
           SET telegraph_path=$2,telegraph_url=$3,updated_at=NOW()
           WHERE id=$1""",
        article_id, page["path"], page["url"],
    )
    return web.json_response({"telegraph": page})

async def admin_article_archive(request: web.Request) -> web.Response:
    _admin_user(request)
    try:
        article_id = int(request.match_info["article_id"])
    except ValueError:
        raise web.HTTPBadRequest(text="Некорректный ID статьи.")
    pool = database._require_pool()
    row = await pool.fetchrow(
        """UPDATE zentrix_articles SET status='archived',updated_at=NOW()
           WHERE id=$1 RETURNING id,slug,title,status""",
        article_id,
    )
    if row is None:
        raise web.HTTPNotFound(text="Статья не найдена.")
    return web.json_response({"article": dict(row)})


def register_content_routes(app: web.Application) -> None:
    app.router.add_get("/api/content/products", public_products)
    app.router.add_get("/api/content/articles", public_articles)
    app.router.add_get("/api/content/articles/{slug}", public_article_detail)
    app.router.add_get("/api/content/admin/products", admin_products_list)
    app.router.add_post("/api/content/admin/products", admin_product_create)
    app.router.add_patch("/api/content/admin/products/{product_id:[0-9]+}", admin_product_update)
    app.router.add_post("/api/content/orders", public_order_create)
    app.router.add_get("/api/content/admin/orders", admin_orders_list)
    app.router.add_patch("/api/content/admin/orders/{order_id:[0-9]+}", admin_order_update)
    app.router.add_get("/api/content/admin/articles", admin_articles_list)
    app.router.add_post("/api/content/admin/articles", admin_article_create)
    app.router.add_patch("/api/content/admin/articles/{article_id:[0-9]+}", admin_article_update)
    app.router.add_post("/api/content/admin/articles/{article_id:[0-9]+}/publish", admin_article_publish)
    app.router.add_post("/api/content/admin/articles/{article_id:[0-9]+}/telegraph", admin_article_telegraph_publish)
    app.router.add_post("/api/content/admin/articles/{article_id:[0-9]+}/archive", admin_article_archive)


def _telegram_handle(value: object) -> str:
    handle = _text(value, 33, required=True).lstrip("@")
    if not TELEGRAM_HANDLE_RE.fullmatch(handle):
        raise ValueError("Укажите корректный Telegram username (5–32 символа: латиница, цифры и _).")
    return "@" + handle.lower()


async def public_order_create(request: web.Request) -> web.Response:
    expected_origin = os.getenv(
        "PUBLIC_SITE_ORIGIN", "https://f-rum-bot-info.onrender.com"
    ).strip().rstrip("/")
    origin = request.headers.get("Origin", "").strip().rstrip("/")
    if not expected_origin or origin != expected_origin:
        raise web.HTTPForbidden(text="Заявки принимаются только с официального сайта ZENTRIX.")
    try:
        data = await request.json()
        if not isinstance(data, dict):
            raise ValueError("Некорректные данные заявки.")
        product_id = int(data.get("product_id", 0))
        if product_id <= 0:
            raise ValueError("Товар не найден.")
        telegram_username = _telegram_handle(data.get("telegram_username"))
        note = _text(data.get("note", ""), MAX_ORDER_NOTE)
    except (ValueError, TypeError) as exc:
        return _json_error(str(exc))
    pool = database._require_pool()
    product = await pool.fetchrow(
        "SELECT id,title FROM zentrix_products WHERE id=$1 AND is_active=TRUE",
        product_id,
    )
    if product is None:
        raise web.HTTPNotFound(text="Предложение больше недоступно.")
    recent = await pool.fetchval(
        """SELECT COUNT(*) FROM zentrix_orders
           WHERE telegram_username=$1
             AND created_at > NOW() - INTERVAL '15 minutes'""",
        telegram_username,
    )
    if recent >= 3:
        return _json_error("Слишком много заявок за короткое время. Попробуйте позже.", 429)
    row = await pool.fetchrow(
        """INSERT INTO zentrix_orders(product_id,product_title,telegram_username,note)
           VALUES($1,$2,$3,$4) RETURNING id,status,created_at""",
        product_id, product["title"], telegram_username, note,
    )
    return web.json_response({
        "order": {
            "id": row["id"],
            "status": row["status"],
            "created_at": row["created_at"].isoformat(),
        },
        "message": "Заявка принята. Сотрудник проекта свяжется с вами в Telegram.",
    }, status=201)


async def admin_orders_list(request: web.Request) -> web.Response:
    _admin_user(request)
    pool = database._require_pool()
    rows = await pool.fetch(
        """SELECT id,product_id,product_title,telegram_username,note,status,created_at,updated_at
           FROM zentrix_orders ORDER BY created_at DESC LIMIT 500"""
    )
    return web.json_response({"orders": [
        {**dict(row), "created_at": row["created_at"].isoformat(),
         "updated_at": row["updated_at"].isoformat()}
        for row in rows
    ]})


async def admin_order_update(request: web.Request) -> web.Response:
    _admin_user(request)
    try:
        order_id = int(request.match_info["order_id"])
        data = await request.json()
        if order_id <= 0 or not isinstance(data, dict):
            raise ValueError("Некорректные данные.")
        status = _text(data.get("status"), 20, required=True)
        if status not in ORDER_STATUSES:
            raise ValueError("Недопустимый статус заявки.")
    except (ValueError, TypeError) as exc:
        return _json_error(str(exc))
    pool = database._require_pool()
    row = await pool.fetchrow(
        """UPDATE zentrix_orders SET status=$2,updated_at=NOW()
           WHERE id=$1 RETURNING id,status,updated_at""",
        order_id, status,
    )
    if row is None:
        raise web.HTTPNotFound(text="Заявка не найдена.")
    result = dict(row)
    result["updated_at"] = row["updated_at"].isoformat()
    return web.json_response({"order": result})
