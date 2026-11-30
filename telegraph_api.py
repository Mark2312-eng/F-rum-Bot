"""Small, server-side client for publishing ZENTRIX articles to Telegraph."""
from __future__ import annotations

import json
import re
from typing import Any

import aiohttp

TELEGRAPH_API = "https://api.telegra.ph"
MAX_CONTENT_BYTES = 64 * 1024


class TelegraphAPIError(RuntimeError):
    """A sanitized Telegraph API failure; never contains request credentials."""


def build_telegraph_content(
    body: str,
    *,
    excerpt: str = "",
    cover_url: str = "",
) -> list[dict[str, Any]]:
    """Convert plain article text into Telegraph's supported Node format."""
    nodes: list[dict[str, Any]] = []
    if cover_url:
        nodes.append({"tag": "img", "attrs": {"src": cover_url}})
    if excerpt.strip():
        nodes.append({"tag": "p", "children": [excerpt.strip()]})

    for paragraph in re.split(r"\n\s*\n", body.strip()):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        lines = paragraph.splitlines()
        children: list[Any] = []
        for index, line in enumerate(lines):
            if index:
                children.append({"tag": "br"})
            if line:
                children.append(line)
        nodes.append({"tag": "p", "children": children or [paragraph]})

    if not nodes:
        raise ValueError("Добавьте текст статьи или краткое описание.")
    encoded = json.dumps(nodes, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(encoded) > MAX_CONTENT_BYTES:
        raise ValueError("Содержимое статьи превышает лимит Telegraph (64 КБ).")
    return nodes


async def publish_telegraph_page(
    access_token: str,
    title: str,
    body: str,
    *,
    excerpt: str = "",
    cover_url: str = "",
    page_path: str | None = None,
) -> dict[str, str]:
    """Create a Telegraph page or update the previously linked page."""
    if not access_token.strip():
        raise TelegraphAPIError("TELEGRAPH_ACCESS_TOKEN не настроен.")
    content = build_telegraph_content(body, excerpt=excerpt, cover_url=cover_url)
    method = "editPage" if page_path else "createPage"
    endpoint = f"{TELEGRAPH_API}/{method}"
    payload = {
        "access_token": access_token.strip(),
        "title": title,
        "author_name": "ZENTRIX",
        "content": json.dumps(content, ensure_ascii=False, separators=(",", ":")),
        "return_content": "false",
    }
    if page_path:
        # Telegraph expects the page path as a POST parameter, not in the URL.
        payload["path"] = page_path
    try:
        timeout = aiohttp.ClientTimeout(total=20, connect=5)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(endpoint, data=payload) as response:
                result = await response.json(content_type=None)
    except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
        raise TelegraphAPIError("Не удалось связаться с Telegraph. Повторите попытку позже.") from exc

    if not isinstance(result, dict) or result.get("ok") is not True:
        error_code = result.get("error", "UNKNOWN_ERROR") if isinstance(result, dict) else "INVALID_RESPONSE"
        safe_code = re.sub(r"[^A-Z0-9_]", "", str(error_code).upper())[:64] or "UNKNOWN_ERROR"
        raise TelegraphAPIError(f"Telegraph отклонил публикацию ({safe_code}).")

    page = result.get("result")
    if not isinstance(page, dict) or not page.get("path"):
        raise TelegraphAPIError("Telegraph вернул некорректный ответ.")
    path = str(page["path"])
    url = str(page.get("url") or f"https://telegra.ph/{path}")
    return {"path": path, "url": url}
