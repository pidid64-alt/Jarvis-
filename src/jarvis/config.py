"""Конфигурация: секреты из .env (pydantic-settings) + YAML-файлы настроек.

Секреты — только через переменные окружения/.env, никогда не в коде и не в YAML.
"""

from __future__ import annotations

import logging
from functools import lru_cache
from pathlib import Path

import yaml
from pydantic import AliasChoices, BaseModel, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

log = logging.getLogger("jarvis.config")


class Settings(BaseSettings):
    """Секреты и окружение (префикс JARVIS_, файл .env в корне проекта)."""

    model_config = SettingsConfigDict(
        env_prefix="JARVIS_", env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    llm_provider: str = "openai_compat"
    llm_base_url: str = "https://openrouter.ai/api/v1"
    llm_api_key: str = ""
    llm_model: str = ""
    llm_timeout: float = 120.0

    telegram_api_id: int | None = None
    telegram_api_hash: str = ""
    telegram_phone: str = ""

    # Бот управления (интерфейс этапа 1; токен выдаёт @BotFather).
    telegram_bot_token: str = ""
    # Telegram user_id владельца; если пусто — владелец определяется первым /start.
    telegram_owner_id: int | None = None

    # Gmail по IMAP (пароль приложения Google).
    gmail_user: str = ""
    gmail_app_password: str = ""

    # Vision uses a separate, optional multimodal endpoint.  It is deliberately
    # not tied to the chat provider: a text-only local model must keep working.
    vision_base_url: str = ""
    vision_api_key: str = ""
    vision_model: str = ""
    vision_timeout: float = 90.0

    @field_validator("telegram_api_id", "telegram_owner_id", mode="before")
    @classmethod
    def _empty_int_to_none(cls, value):
        """Пустая строка в .env (ключ ещё не заполнен) — это «нет значения», а не ошибка."""
        if value in ("", None):
            return None
        return value

    data_dir: Path = Path("data")
    config_dir: Path = Path("config")


# ---------- assistant.yaml ----------

class AgentConfig(BaseModel):
    max_steps: int = 12
    temperature: float = 0.3
    max_tokens: int = 2048
    recent_messages: int = 12
    recall_top_k: int = 5


class WebConfig(BaseModel):
    user_agent: str = "Mozilla/5.0 (compatible; JarvisAssistant/0.1; +personal)"
    respect_robots: bool = True
    rate_limit_seconds: float = 1.5
    cache_ttl_seconds: int = 86400
    max_content_chars: int = 12000
    request_timeout: float = 20.0


class MemoryConfig(BaseModel):
    vectors_enabled: bool = True


class BriefingConfig(BaseModel):
    enabled: bool = True
    time: str = "08:00"  # местное время, ЧЧ:ММ


class MonitoringConfig(BaseModel):
    enabled: bool = True
    # assistant.yaml historically used interval_minutes while the Python code
    # used interval_min.  Accept both names instead of silently discarding the
    # whole YAML file on validation errors.
    interval_min: int = Field(
        default=30,
        validation_alias=AliasChoices("interval_min", "interval_minutes"),
        ge=1,
        le=10080,
    )


class PilotConfig(BaseModel):
    enabled: bool = False
    max_steps: int = Field(default=12, ge=1, le=40)
    max_retries: int = Field(default=2, ge=0, le=5)
    confirm_all_actions: bool = True
    idle_timeout_minutes: int = Field(default=5, ge=1, le=120)


class VisionConfig(BaseModel):
    enabled: bool = False
    local_only: bool = True
    max_image_bytes: int = Field(default=8_000_000, ge=10_000, le=30_000_000)
    camera_index: int = Field(default=0, ge=0, le=16)


class VoiceConfig(BaseModel):
    continuous_listening: bool = False
    wake_word: str = "jarvis"
    voice_id_enabled: bool = False
    voice_id_threshold: float = Field(default=0.55, ge=0.0, le=1.0)
    language: str = "ru"  # ru | en | auto (auto lazily loads both local STT models)


class DevicesConfig(BaseModel):
    enabled: bool = False
    # The HTTP server must be bound to loopback or to a user-configured VPN
    # interface.  It is never exposed to the public internet by this project.
    bind_host: str = "127.0.0.1"
    port: int = Field(default=8765, ge=1, le=65535)


class SchedulerConfig(BaseModel):
    enabled: bool = True
    briefing: BriefingConfig = BriefingConfig()
    monitoring: MonitoringConfig = MonitoringConfig()


class AutoRule(BaseModel):
    """Разрешение на исходящее действие без подтверждения."""

    tool: str
    chat_id: str | None = None


class ApprovalsConfig(BaseModel):
    auto: list[AutoRule] = Field(default_factory=list)


class AssistantConfig(BaseModel):
    agent: AgentConfig = AgentConfig()
    web: WebConfig = WebConfig()
    memory: MemoryConfig = MemoryConfig()
    scheduler: SchedulerConfig = SchedulerConfig()
    pilot: PilotConfig = PilotConfig()
    vision: VisionConfig = VisionConfig()
    voice: VoiceConfig = VoiceConfig()
    devices: DevicesConfig = DevicesConfig()
    approvals: ApprovalsConfig = ApprovalsConfig()


# ---------- connectors.yaml ----------

class TelegramConnectorConfig(BaseModel):
    enabled: bool = True
    session_file: str = "data/sessions/telegram.session"
    mode: str = "read_only"  # read_only | draft | auto (этап 2)
    allowed_chats: list[str] = Field(default_factory=list)


class GmailConnectorConfig(BaseModel):
    enabled: bool = True
    mode: str = "read_only"  # read_only | draft | auto (отправка — этап 3)


class ConnectorsConfig(BaseModel):
    telegram: TelegramConnectorConfig = TelegramConnectorConfig()
    gmail: GmailConnectorConfig = GmailConnectorConfig()


# ---------- mcp_servers.yaml ----------

class MCPServerConfig(BaseModel):
    name: str
    transport: str = "stdio"  # stdio | http | sse
    command: str = ""
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    url: str = ""
    headers: dict[str, str] = Field(default_factory=dict)
    enabled: bool = True
    allowed_tools: list[str] | None = None
    read_only: bool = False
    # Точечные переопределения класса действия инструментов.
    tool_side_effects: dict[str, str] = Field(default_factory=dict)


class MCPConfig(BaseModel):
    servers: list[MCPServerConfig] = Field(default_factory=list)


# ---------- загрузчики ----------

@lru_cache
def get_settings() -> Settings:
    return Settings()


def _load_yaml_model(path: Path, model_cls: type, default: BaseModel) -> BaseModel:
    """Читает YAML; при отсутствии/ошибке возвращает значения по умолчанию."""
    if not path.exists():
        log.warning("Конфиг %s не найден — используются значения по умолчанию", path)
        return default
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return model_cls.model_validate(data)
    except Exception:
        log.exception("Не удалось прочитать %s — используются значения по умолчанию", path)
        return default


def load_assistant_config(path: Path) -> AssistantConfig:
    cfg = _load_yaml_model(path, AssistantConfig, AssistantConfig())
    return cfg  # type: ignore[return-value]


def load_connectors_config(path: Path) -> ConnectorsConfig:
    cfg = _load_yaml_model(path, ConnectorsConfig, ConnectorsConfig())
    return cfg  # type: ignore[return-value]


def load_mcp_config(path: Path) -> MCPConfig:
    cfg = _load_yaml_model(path, MCPConfig, MCPConfig())
    return cfg  # type: ignore[return-value]
