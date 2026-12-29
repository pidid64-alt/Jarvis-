"""Уведомления владельцу: Telegram-бот (основной канал) + журнал (фолбэк)."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from pathlib import Path

import httpx

from jarvis.config import Settings

log = logging.getLogger("jarvis.notify")


class TelegramNotifier:
    """Шлёт сообщения владельцу через бот-API (httpx, без aiogram).

    chat_id владельца берётся из JARVIS_TELEGRAM_OWNER_ID либо из
    data/bot_owner.json (файл создаётся при первом /start бота).
    """

    def __init__(self, token: str, data_dir: Path, owner_id: int | None = None):
        self._token = token
        self._owner_file = data_dir / "bot_owner.json"
        self._owner_id = owner_id
        self._client = httpx.AsyncClient(timeout=15.0)

    async def _chat_id(self) -> int | None:
        if self._owner_id:
            return self._owner_id
        try:
            return json.loads(self._owner_file.read_text(encoding="utf-8")).get("owner_id")
        except Exception:
            return None

    async def send(self, text: str) -> bool:
        chat_id = await self._chat_id()
        if not self._token or not chat_id:
            log.warning("Уведомление не отправлено (нет токена бота или владельца): %.200s", text)
            return False
        try:
            resp = await self._client.post(
                f"https://api.telegram.org/bot{self._token}/sendMessage",
                json={"chat_id": chat_id, "text": text[:3900]},
            )
            if resp.status_code != 200:
                log.warning("Telegram ответил %s на уведомление", resp.status_code)
                return False
            return True
        except httpx.HTTPError as e:
            log.warning("Сеть при отправке уведомления: %s", e)
            return False

    async def close(self) -> None:
        await self._client.aclose()


class LocalNotificationLog:
    """Durable fallback notification journal for timers/alarms/reminders.

    It is deliberately a journal, not a claim of an OS-level toast.  Telegram
    remains the primary push channel when configured.
    """

    def __init__(self, data_dir: Path):
        self.path = Path(data_dir) / "notifications.jsonl"
        self._lock = threading.Lock()

    async def send(self, text: str) -> bool:
        record = {"ts": time.time(), "text": str(text)[:3900]}

        def write() -> None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self._lock, self.path.open("a", encoding="utf-8") as output:
                output.write(json.dumps(record, ensure_ascii=False) + "\n")
                output.flush()

        await asyncio.to_thread(write)
        return True

    async def close(self) -> None:
        return None


class CompositeNotifier:
    def __init__(self, *notifiers):
        self._notifiers = notifiers

    async def send(self, text: str) -> bool:
        results = []
        for notifier in self._notifiers:
            try:
                results.append(bool(await notifier.send(text)))
            except Exception:
                log.debug("Notification channel failed", exc_info=True)
                results.append(False)
        return any(results)

    async def close(self) -> None:
        for notifier in self._notifiers:
            try:
                await notifier.close()
            except Exception:
                log.debug("Notification close failed", exc_info=True)


def create_notifier(settings: Settings, data_dir: Path) -> CompositeNotifier:
    local = LocalNotificationLog(data_dir)
    telegram = TelegramNotifier(settings.telegram_bot_token, data_dir, settings.telegram_owner_id)
    return CompositeNotifier(local, telegram)


__all__ = [
    "CompositeNotifier",
    "LocalNotificationLog",
    "TelegramNotifier",
    "create_notifier",
]
