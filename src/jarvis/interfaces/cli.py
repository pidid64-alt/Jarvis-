"""CLI-интерфейс «Джарвиса»: чат, чтение страниц, MCP, память, Telegram, аудит."""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from pathlib import Path

import typer
from rich.console import Console
from rich.panel import Panel
from rich.prompt import Confirm, Prompt
from rich.table import Table

from jarvis.config import get_settings
from jarvis.core.tools.base import ConfirmRequest
from jarvis.core.tools.builtin.system import execute_quick_command, parse_quick_command
from jarvis.interfaces.runtime import Runtime, build_runtime, shutdown_runtime

app = typer.Typer(
    help="«Джарвис» — личный ИИ-ассистент (MVP: CLI, MCP, веб-парсер, Telegram read-only)",
    no_args_is_help=True,
)
memory_app = typer.Typer(help="Долговременная память: смотреть/править/удалять факты")
telegram_app = typer.Typer(help="Telegram-коннектор (ваш юзер-аккаунт)")
mcp_app = typer.Typer(help="MCP-серверы")
app.add_typer(memory_app, name="memory")
app.add_typer(telegram_app, name="telegram")
app.add_typer(mcp_app, name="mcp")

console = Console()

Path("data").mkdir(exist_ok=True)  # каталог для журнала
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(name)s %(levelname)s %(message)s",
    handlers=[logging.FileHandler("data/jarvis.log", encoding="utf-8")],
)
log = logging.getLogger("jarvis.cli")


def _setup_stdio() -> None:
    # Консоль Windows по умолчанию не UTF-8 — форсируем, чтобы русский текст не ломался.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass


async def _confirmer(request: ConfirmRequest) -> bool:
    args_preview = json.dumps(request.args, ensure_ascii=False, indent=2)
    if len(args_preview) > 2000:
        args_preview = args_preview[:2000] + "\n…"
    console.print(
        Panel.fit(
            f"[bold yellow]Требуется подтверждение[/]\n"
            f"Инструмент: [bold]{request.tool.name}[/]\n"
            f"Причина: {request.reason}\n"
            f"Источник: {request.tool.source}\n\n{args_preview}",
            border_style="yellow",
        )
    )
    return Confirm.ask("Выполнить действие?", default=False)


def _observer(event: str, **details) -> None:
    tool = details.get("tool", "")
    if event == "start":
        console.print(f"  [dim]⚙ {tool}…[/]")
    elif event == "done":
        sec = details.get("seconds", 0)
        console.print(f"  [dim green]✓ {tool} ({sec:.1f} с)[/]")
    elif event == "denied":
        console.print(f"  [dim red]✗ {tool} — отклонено[/]")
    elif event == "error":
        console.print(f"  [dim red]✗ {tool} — {details.get('error', 'ошибка')}[/]")


async def _build(**kwargs) -> Runtime:
    # Общие настройки сборки для всех команд; CLI всегда подписывается на события
    # исполнения и подключает подтверждения действий.
    rt = await build_runtime(confirmer=_confirmer, **kwargs)
    rt.registry._observer = _observer
    return rt


def _print_mcp_statuses(rt: Runtime) -> None:
    if rt.mcp is None:
        console.print("MCP отключён в этой сессии.")
        return
    table = Table(title="MCP-серверы")
    table.add_column("Имя")
    table.add_column("Транспорт")
    table.add_column("Состояние")
    table.add_column("Инструментов", justify="right")
    for s in rt.mcp.statuses:
        color = {"connected": "green", "error": "red", "disabled": "dim"}.get(s.state, "white")
        state = s.state if not s.error else f"{s.state}: {s.error[:80]}"
        table.add_row(s.name, s.transport, f"[{color}]{state}[/]", str(s.tools))
    console.print(table)


# ================================ ЧАТ ================================


@app.command()
def chat():
    """Интерактивный чат с ассистентом (полный агент + инструменты)."""
    _setup_stdio()
    asyncio.run(_chat())


async def _chat() -> None:
    try:
        rt = await _build(with_llm=True)
    except Exception as e:
        console.print(f"[red]Не удалось запустить ассистента:[/] {e}")
        console.print("Проверьте .env (см. .env.example): ключ модели обязателен для чата.")
        raise typer.Exit(1)

    assert rt.agent is not None
    session_id = "cli-main"
    console.print(
        Panel.fit(
            f"Модель: [bold]{get_settings().llm_model}[/] ({get_settings().llm_provider})\n"
            f"Инструментов: {len(rt.registry.all())}\n"
            f"Telegram: {'подключён' if rt.telegram else 'нет'}\n"
            "Команды: /help, /tools, /reset, /mcp, /exit",
            title="🤖 Джарвис",
            border_style="cyan",
        )
    )
    try:
        while True:
            try:
                text = Prompt.ask("[bold cyan]Ты[/]").strip()
            except (EOFError, KeyboardInterrupt):
                break
            if not text:
                continue
            if text == "/exit":
                break
            if text == "/help":
                console.print("Команды: /help, /tools (список инструментов), /reset (новая сессия), /mcp (статусы и reload), /exit")
                continue
            if text == "/tools":
                _print_tools(rt)
                continue
            if text == "/reset":
                session_id = f"cli-{asyncio.get_running_loop().time():.0f}"
                console.print("[dim]Сессия диалога сброшена.[/]")
                continue
            if text == "/mcp":
                _print_mcp_statuses(rt)
                continue

            quick = await execute_quick_command(text, rt.registry, _confirmer)
            if quick is not None:
                console.print(Panel(quick.output, title="[bold green]Системная команда[/]", border_style="green"))
                continue
            with console.status("[bold cyan]Джарвис думает…[/]"):
                answer = await rt.agent.handle(text, session_id)
            console.print(Panel(answer, title="[bold magenta]Джарвис[/]", border_style="magenta"))
    finally:
        await shutdown_runtime(rt)


@app.command()
def once(question: str):
    """Одиночный вопрос ассистенту без интерактива (удобно для проверки)."""
    _setup_stdio()
    asyncio.run(_once(question))


async def _once(question: str) -> None:
    try:
        rt = await _build(with_llm=True)
    except Exception as e:
        console.print(f"[red]Не удалось запустить ассистента:[/] {e}")
        raise typer.Exit(1)
    try:
        quick = await execute_quick_command(question, rt.registry, _confirmer)
        if quick is not None:
            console.print(Panel(quick.output, title="Системная команда", border_style="green"))
            return
        assert rt.agent is not None
        answer = await rt.agent.handle(question, "cli-once")
        console.print(Panel(answer, title="Джарвис", border_style="magenta"))
    finally:
        await shutdown_runtime(rt)


@app.command("system")
def system_command(text: str):
    """Выполнить короткую локальную команду без запуска LLM (например, 'время')."""
    _setup_stdio()
    asyncio.run(_system_command(text))


async def _system_command(text: str) -> None:
    if parse_quick_command(text) is None:
        console.print("[red]Не распознана короткая системная команда.[/]")
        raise typer.Exit(1)
    rt = await _build(with_llm=False, with_mcp=False, with_telegram=False, with_scheduler=False)
    try:
        result = await execute_quick_command(text, rt.registry, _confirmer)
        assert result is not None
        console.print(result.output)
    finally:
        await shutdown_runtime(rt)


# ============================ ИНСТРУМЕНТЫ ============================


@app.command("tools")
def tools_list():
    """Список всех инструментов в реестре (встроенные + MCP)."""
    _setup_stdio()
    asyncio.run(_tools_list())


async def _tools_list() -> None:
    rt = await _build(with_llm=False)
    try:
        _print_tools(rt)
    finally:
        await shutdown_runtime(rt)


def _print_tools(rt: Runtime) -> None:
    table = Table(title=f"Реестр инструментов ({len(rt.registry.all())})")
    table.add_column("Имя")
    table.add_column("Класс")
    table.add_column("Источник")
    table.add_column("Описание", overflow="fold")
    for tool in sorted(rt.registry.all(), key=lambda t: t.name):
        color = {"read": "green", "write": "yellow", "outbound": "red", "high_stakes": "bold red"}.get(
            tool.side_effect, "white"
        )
        table.add_row(tool.name, f"[{color}]{tool.side_effect}[/]", tool.source, tool.description[:120])
    console.print(table)


# ================================ ВЕБ ================================


@app.command()
def fetch(
    url: str,
    max_chars: int = typer.Option(3000, "--max-chars", help="Лимит длины вывода"),
    no_cache: bool = typer.Option(False, "--no-cache", help="Игнорировать кеш"),
    js: bool = typer.Option(False, "--js", help="Рендер через headless-браузер (динамические страницы)"),
):
    """Прочитать веб-страницу и показать извлечённый markdown (без модели)."""
    _setup_stdio()
    asyncio.run(_fetch(url, max_chars, no_cache, js))


async def _fetch(url: str, max_chars: int, no_cache: bool, js: bool = False) -> None:
    rt = await _build(with_llm=False)
    try:
        if js:
            html = await rt.browser.fetch_html(url)
            parser = rt.sites.pick(url)
            page = await parser.parse(html, url)
            text = parser.normalize(page, max_chars)
            title = f"{page.title or url} [браузер]"
        else:
            parser = rt.sites.pick(url)
            result = await parser.fetch(url)
            page = await parser.parse(result.html, result.url)
            text = parser.normalize(page, max_chars)
            title = f"{page.title or url} {'(кеш)' if result.from_cache else ''}"
        console.print(Panel(text, title=title))
    finally:
        await shutdown_runtime(rt)


# =============================== ПАМЯТЬ ===============================


@memory_app.command("list")
def memory_list(kind: str = typer.Option(None, "--kind", help="fact|contact|task|note")):
    """Все факты долгосрочной памяти."""
    _setup_stdio()
    asyncio.run(_memory_list(kind))


async def _memory_list(kind: str | None) -> None:
    rt = await _build(with_llm=False, with_mcp=False, with_telegram=False)
    try:
        facts = await rt.memory.list_facts(kind)
        if not facts:
            console.print("Память пуста.")
            return
        table = Table(title=f"Факты памяти ({len(facts)})")
        for col in ("id", "Вид", "Текст", "Обновлён"):
            table.add_column(col)
        for f in facts:
            table.add_row(str(f["id"]), f["kind"], f["text"][:150], str(f["updated_at"]))
        console.print(table)
    finally:
        await shutdown_runtime(rt)


@memory_app.command("show")
def memory_show(fact_id: int):
    """Показать факт целиком."""
    _setup_stdio()
    asyncio.run(_memory_show(fact_id))


async def _memory_show(fact_id: int) -> None:
    rt = await _build(with_llm=False, with_mcp=False, with_telegram=False)
    try:
        fact = await rt.memory.get_fact(fact_id)
        console.print(fact if fact else f"Факт {fact_id} не найден.")
    finally:
        await shutdown_runtime(rt)


@memory_app.command("edit")
def memory_edit(fact_id: int, text: str = typer.Option(..., "--text", help="Новый текст факта")):
    """Исправить текст факта."""
    _setup_stdio()
    asyncio.run(_memory_edit(fact_id, text))


async def _memory_edit(fact_id: int, text: str) -> None:
    rt = await _build(with_llm=False, with_mcp=False, with_telegram=False)
    try:
        await rt.memory.update_fact(fact_id, text)
        console.print(f"[green]Факт {fact_id} обновлён.[/]")
    finally:
        await shutdown_runtime(rt)


@memory_app.command("delete")
def memory_delete(fact_id: int):
    """Удалить факт (спросит подтверждение)."""
    _setup_stdio()
    asyncio.run(_memory_delete(fact_id))


async def _memory_delete(fact_id: int) -> None:
    rt = await _build(with_llm=False, with_mcp=False, with_telegram=False)
    try:
        fact = await rt.memory.get_fact(fact_id)
        if not fact:
            console.print(f"Факт {fact_id} не найден.")
            return
        console.print(f"[yellow]{fact['text'][:300]}[/]")
        if Confirm.ask("Удалить этот факт?", default=False):
            await rt.memory.delete_fact(fact_id)
            console.print("[green]Удалено.[/]")
    finally:
        await shutdown_runtime(rt)


# ============================== TELEGRAM ==============================


@telegram_app.command("login")
def telegram_login(
    force_sms: bool = typer.Option(False, "--sms", help="Прислать код СМС или звонком, а не в приложение"),
):
    """Интерактивный вход в Telegram (телефон + код из приложения/СМС)."""
    _setup_stdio()
    asyncio.run(_telegram_login(force_sms))


@telegram_app.command("bot")
def telegram_bot():
    """Запустить Telegram-бота управления (нужен JARVIS_TELEGRAM_BOT_TOKEN)."""
    _setup_stdio()
    from jarvis.interfaces.tg_bot import run_bot

    try:
        asyncio.run(run_bot())
    except SystemExit as e:
        console.print(f"[red]{e}[/]")
        raise typer.Exit(1)
    except KeyboardInterrupt:
        console.print("\nБот остановлен.")


async def _telegram_login(force_sms: bool = False) -> None:
    settings = get_settings()
    if not settings.telegram_api_id or not settings.telegram_api_hash:
        console.print("[red]Сначала задайте JARVIS_TELEGRAM_API_ID и JARVIS_TELEGRAM_API_HASH в .env[/]")
        console.print("Ключи создаются на https://my.telegram.org → API development tools.")
        raise typer.Exit(1)
    from telethon import TelegramClient

    session_dir = settings.data_dir / "sessions"
    session_dir.mkdir(parents=True, exist_ok=True)
    client = TelegramClient(
        str(session_dir / "telegram.session"),
        settings.telegram_api_id,
        settings.telegram_api_hash,
    )

    # Телефон: из .env или спрашиваем вручную (формат обязателен: +79991234567).
    phone = settings.telegram_phone.strip() or None
    if phone is None:
        console.print("Телефон не задан в .env (JARVIS_TELEGRAM_PHONE) — введу вручную.")
        phone = Prompt.ask("Номер телефона аккаунта Telegram", default="").strip() or None
    if phone is None:
        console.print("[red]Без номера телефона войти нельзя. Попробуйте ещё раз.[/]")
        raise typer.Exit(1)
    if not phone.startswith("+"):
        console.print(f"[yellow]Похоже, нет «+» в начале ({phone}). Добавляю.[/]")
        phone = "+" + phone.lstrip("+").strip()

    console.print(
        f"Отправляю код подтверждения на {phone} "
        f"({'СМС/звонок' if force_sms else 'в приложение Telegram, чат от сервиса «Telegram»'})…"
    )
    try:
        await client.start(phone=phone, force_sms=force_sms)
    except Exception as e:
        console.print(f"[red]Вход не удался:[/] {type(e).__name__}: {e}")
        console.print("Проверьте номер (с «+» и кодом страны) и попробуйте ещё раз.")
        raise typer.Exit(1)

    me = await client.get_me()
    name = " ".join(part for part in (me.first_name, me.last_name or "") if part)
    console.print(f"[green]Готово:[] вошли как {name} (@{getattr(me, 'username', None)})")
    console.print("Сессия сохранена в data/sessions/telegram.session — теперь доступно чтение.")
    await client.disconnect()


@telegram_app.command("unread")
def telegram_unread(limit_dialogs: int = typer.Option(30)):
    """Сводка непрочитанного в Telegram (проверка коннектора без модели)."""
    _setup_stdio()
    asyncio.run(_telegram_unread(limit_dialogs))


async def _telegram_unread(limit_dialogs: int) -> None:
    rt = await _build(with_llm=False, with_mcp=False)
    try:
        if rt.telegram is None:
            console.print("[red]Telegram не подключён.[/] Выполните `jarvis telegram login`.")
            raise typer.Exit(1)
        console.print(Panel(await rt.telegram.unread_summary(limit_dialogs), title="Telegram: непрочитанное"))
    finally:
        await shutdown_runtime(rt)


# ================================ MCP ================================


@mcp_app.command("list")
def mcp_list():
    """Подключить MCP-серверы из конфига и показать статус."""
    _setup_stdio()
    asyncio.run(_mcp_list())


async def _mcp_list() -> None:
    rt = await _build(with_llm=False, with_telegram=False)
    try:
        _print_mcp_statuses(rt)
    finally:
        await shutdown_runtime(rt)


# ============================ ЭТАП 2: ПЛАНИРОВЩИК ============================


@app.command()
def remind(
    text: str,
    in_minutes: float = typer.Option(None, "--in", help="Через сколько минут"),
    at: str = typer.Option(None, "--at", help="Время 'ГГГГ-ММ-ДД ЧЧ:ММ'"),
    daily: str = typer.Option(None, "--daily", help="Ежедневно в 'ЧЧ:ММ'"),
):
    """Создать напоминание (уведомление придёт в Telegram-бота)."""
    _setup_stdio()
    asyncio.run(_remind(text, in_minutes, at, daily))


async def _remind(text: str, in_minutes: float | None, at: str | None, daily: str | None) -> None:
    from jarvis.scheduler import runner

    if in_minutes is not None:
        next_run, repeat = runner.compute_in_minutes(in_minutes), None
    elif at:
        try:
            next_run, repeat = runner.compute_at(at), None
        except ValueError as e:
            console.print(f"[red]{e}[/]")
            raise typer.Exit(1)
    elif daily:
        next_run, repeat = runner.compute_daily(daily), runner._DAY_SECONDS
    else:
        console.print("Укажи время: --in 30, --at '2026-10-26 18:00' или --daily '09:00'")
        raise typer.Exit(1)
    rt = await _build(with_llm=False, with_mcp=False, with_telegram=False, with_scheduler=False)
    try:
        from datetime import datetime

        job_id = await rt.memory.add_job("reminder", next_run, interval_seconds=repeat, payload={"text": text})
        console.print(f"[green]Напоминание создано (id={job_id})[/]: {datetime.fromtimestamp(next_run):%d.%m.%Y %H:%M} — {text}")
        console.print("Уведомление придёт в Telegram-бота (запусти `jarvis telegram bot` или `jarvis scheduler`).")
    finally:
        await shutdown_runtime(rt)


@app.command("timer")
def timer(text: str, seconds: float = typer.Option(..., "--seconds")):
    """Создать постоянный таймер (от 1 секунды до 7 дней)."""
    _setup_stdio()
    asyncio.run(_timer(text, seconds))


async def _timer(text: str, seconds: float) -> None:
    if not 1 <= seconds <= 604800:
        console.print("[red]Таймер: от 1 секунды до 7 дней.[/]")
        raise typer.Exit(1)
    from jarvis.scheduler import runner

    rt = await _build(with_llm=False, with_mcp=False, with_telegram=False, with_scheduler=False)
    try:
        job_id = await rt.memory.add_job(
            "timer", runner.compute_in_minutes(seconds / 60), payload={"text": text}
        )
        console.print(f"Таймер создан (id={job_id}): {text}")
    finally:
        await shutdown_runtime(rt)


@app.command("alarm")
def alarm(
    text: str,
    at: str = typer.Option(None, "--at", help="ГГГГ-ММ-ДД ЧЧ:ММ"),
    daily: str = typer.Option(None, "--daily", help="Ежедневно ЧЧ:ММ"),
):
    """Создать постоянный будильник в SQLite."""
    _setup_stdio()
    asyncio.run(_alarm(text, at, daily))


async def _alarm(text: str, at: str | None, daily: str | None) -> None:
    from jarvis.scheduler import runner

    try:
        if at:
            next_run, repeat = runner.compute_at(at), None
        elif daily:
            next_run, repeat = runner.compute_daily(daily), runner._DAY_SECONDS
        else:
            console.print("Укажите --at 'ГГГГ-ММ-ДД ЧЧ:ММ' или --daily 'ЧЧ:ММ'")
            raise typer.Exit(1)
    except ValueError as exc:
        console.print(f"[red]{exc}[/]")
        raise typer.Exit(1) from exc
    rt = await _build(with_llm=False, with_mcp=False, with_telegram=False, with_scheduler=False)
    try:
        job_id = await rt.memory.add_job(
            "alarm", next_run, interval_seconds=repeat, payload={"text": text}
        )
        console.print(f"Будильник создан (id={job_id}): {text}")
    finally:
        await shutdown_runtime(rt)


@app.command()
def jobs():
    """Все задания планировщика."""
    _setup_stdio()
    asyncio.run(_jobs())


async def _jobs() -> None:
    from datetime import datetime

    rt = await _build(with_llm=False, with_mcp=False, with_telegram=False, with_scheduler=False)
    try:
        all_jobs = await rt.memory.list_jobs()
        if not all_jobs:
            console.print("Заданий нет.")
            return
        table = Table(title=f"Задания планировщика ({len(all_jobs)})")
        for col in ("id", "Тип", "Следующий запуск", "Повтор", "Данные"):
            table.add_column(col)
        for j in all_jobs:
            table.add_row(
                str(j["id"]),
                j["kind"],
                datetime.fromtimestamp(j["next_run"]).strftime("%d.%m %H:%M"),
                "ежедневно" if j["interval_seconds"] == 86400 else ("каждые %s мин" % (j["interval_seconds"] // 60) if j["interval_seconds"] else "—"),
                str(j["payload"].get("text", ""))[:60],
            )
        console.print(table)
    finally:
        await shutdown_runtime(rt)


@app.command()
def briefing():
    """Показать утренний брифинг прямо сейчас."""
    _setup_stdio()
    asyncio.run(_briefing())


async def _briefing() -> None:
    rt = await _build(with_llm=False, with_mcp=False)
    try:
        if rt.scheduler is None:
            console.print("[red]Планировщик отключён в конфиге.[/]")
            raise typer.Exit(1)
        console.print(Panel(await rt.scheduler.compose_briefing(), title="☕ Брифинг"))
    finally:
        await shutdown_runtime(rt)


@app.command()
def scheduler():
    """Запустить планировщик без бота (напоминания/брифинги/мониторинг)."""
    _setup_stdio()
    asyncio.run(_scheduler())


async def _scheduler() -> None:
    rt = await _build(with_llm=False)
    try:
        if rt.scheduler is None:
            console.print("[red]Планировщик отключён в assistant.yaml.[/]")
            raise typer.Exit(1)
        await rt.scheduler.start()
        console.print("[green]Планировщик работает[/] (Ctrl+C — остановить)")
        import asyncio as aio

        await aio.Event().wait()  # спим вечно; выход по Ctrl+C
    except KeyboardInterrupt:
        pass
    finally:
        await shutdown_runtime(rt)


# ============================ ЭТАП 2: СТИЛЬ ============================


style_app = typer.Typer(help="Примеры твоих сообщений для черновиков в твоём стиле")
app.add_typer(style_app, name="style")


@style_app.command("add")
def style_add(text: str):
    """Добавить пример своего сообщения (для few-shot стиля)."""
    _setup_stdio()
    asyncio.run(_style_add(text))


async def _style_add(text: str) -> None:
    rt = await _build(with_llm=False, with_mcp=False, with_telegram=False, with_scheduler=False)
    try:
        example_id = await rt.memory.add_style_example(text)
        console.print(f"[green]Сохранён пример стиля (id={example_id}).[/]")
    finally:
        await shutdown_runtime(rt)


@style_app.command("list")
def style_list():
    """Все примеры стиля."""
    _setup_stdio()
    asyncio.run(_style_list())


async def _style_list() -> None:
    rt = await _build(with_llm=False, with_mcp=False, with_telegram=False, with_scheduler=False)
    try:
        examples = await rt.memory.list_style_examples()
        if not examples:
            console.print("Примеров стиля пока нет — добавь: jarvis style add \"твоё типичное сообщение\"")
            return
        for e in examples:
            console.print(f"[dim]id={e['id']}[/] {e['text'][:160]}")
    finally:
        await shutdown_runtime(rt)


@style_app.command("delete")
def style_delete(example_id: int):
    """Удалить пример стиля по id."""
    _setup_stdio()
    asyncio.run(_style_delete(example_id))


async def _style_delete(example_id: int) -> None:
    rt = await _build(with_llm=False, with_mcp=False, with_telegram=False, with_scheduler=False)
    try:
        await rt.memory.delete_style_example(example_id)
        console.print(f"[green]Пример {example_id} удалён.[/]")
    finally:
        await shutdown_runtime(rt)


@app.command()
def web(
    host: str = typer.Option("127.0.0.1", "--host", help="0.0.0.0 — открыть доступ с телефона в Wi-Fi"),
    port: int = typer.Option(8080, "--port"),
):
    """Веб-интерфейс Джарвиса в браузере (http://127.0.0.1:8080)."""
    _setup_stdio()
    asyncio.run(_web(host, port))


async def _web(host: str, port: int) -> None:
    import uvicorn

    rt = await _build(with_llm=True)
    try:
        if rt.scheduler is not None:
            await rt.scheduler.start()  # напоминания/брифинги работают и здесь
        from jarvis.interfaces.webui import create_app

        app = create_app(rt)
        console.print(f"[green]Веб-интерфейс запущен:[/] http://{host}:{port}")
        if host == "0.0.0.0":
            console.print("С телефона в той же Wi-Fi сети: http://<IP-этого-ПК>:8080")
        config = uvicorn.Config(app, host=host, port=port, log_level="warning")
        server = uvicorn.Server(config)
        await server.serve()
    finally:
        await shutdown_runtime(rt)


# ============================ GOOGLE (OAuth) ============================


google_app = typer.Typer(help="Google: OAuth-вход (Gmail, Docs, Sheets, Drive)")
app.add_typer(google_app, name="google")


@google_app.command("login")
def google_login():
    """Вход в Google через браузер (как у Claude). Нужен credentials.json."""
    _setup_stdio()
    from pathlib import Path

    from jarvis.connectors.base import ConnectorError
    from jarvis.connectors.google_oauth import GoogleOAuthConnector

    connector = GoogleOAuthConnector(Path("credentials.json"), Path("data/google_token.json"))
    if not connector.credentials_configured:
        console.print("[red]Нет файла credentials.json в корне проекта.[/]")
        console.print(
            "Как получить (5 минут):\n"
            "1) console.cloud.google.com → создать проект\n"
            "2) APIs & Services → Library → включить: Gmail API, Google Docs API,\n"
            "   Google Sheets API, Google Drive API\n"
            "3) APIs & Services → OAuth consent screen → External → добавить себя\n"
            "   в Test users\n"
            "4) Credentials → Create credentials → OAuth client ID → Desktop app\n"
            "5) Скачать JSON → переименовать в credentials.json → положить сюда\n"
            "6) снова `jarvis google login` — откроется браузер, нажмите «Разрешить»"
        )
        raise typer.Exit(1)
    console.print("Открываю браузер для входа в Google… (разрешите доступ и вернитесь сюда)")
    try:
        message = connector.login_interactive()
    except ConnectorError as e:
        console.print(f"[red]Вход не удался:[/] {e}")
        raise typer.Exit(1)
    console.print(f"[green]{message}[/]")


@google_app.command("status")
def google_status():
    """Состояние Google-интеграции."""
    _setup_stdio()
    from pathlib import Path

    from jarvis.connectors.google_oauth import GoogleOAuthConnector

    connector = GoogleOAuthConnector(Path("credentials.json"), Path("data/google_token.json"))
    if connector.authorized:
        console.print("[green]Google: вход выполнен[/] — Gmail, Docs, Sheets, Drive доступны (только чтение).")
    else:
        console.print(f"[yellow]Google не активен:[/] {connector.problem_text()}")


# =============================== АУДИТ ===============================


@app.command()
def audit(limit: int = typer.Option(30, "--limit", "-n")):
    """Журнал последних действий агента."""
    _setup_stdio()
    asyncio.run(_audit(limit))


async def _audit(limit: int) -> None:
    rt = await _build(with_llm=False, with_mcp=False, with_telegram=False)
    try:
        rows = await rt.audit.recent(limit)
        if not rows:
            console.print("Журнал пуст.")
            return
        from datetime import datetime

        table = Table(title=f"Журнал действий (последние {len(rows)})")
        for col in ("Время", "Инструмент", "Решение", "Статус", "Ошибка", "Подтвердил"):
            table.add_column(col)
        for r in rows:
            ts = datetime.fromtimestamp(r["ts"]).strftime("%d.%m %H:%M:%S")
            table.add_row(
                ts, r["tool"], r["decision"], r["status"], (r["error"] or "")[:60], r["confirmed_by"] or ""
            )
        console.print(table)
    finally:
        await shutdown_runtime(rt)


# ============================== VOICE ==============================


voice_app = typer.Typer(help="Локальная речь, wake word и optional Voice ID")
app.add_typer(voice_app, name="voice")


def _voice_options(language: str | None = None, no_wake: bool = False):
    from jarvis.interfaces.preferences import load_preferences
    from jarvis.voice_id import VoiceID, VoiceIDConfig
    from jarvis.voice_runtime import VoiceRuntime

    settings = get_settings()
    preferences = load_preferences(settings.data_dir)
    selected_language = language or preferences.get("speech_language", "ru")
    voice_id = None
    if preferences.get("voice_id_enabled", False):
        voice_id = VoiceID(
            settings.data_dir,
            VoiceIDConfig(
                enabled=True,
                threshold=float(preferences.get("voice_id_threshold", 0.55)),
            ),
        )
    runtime = VoiceRuntime(
        settings.data_dir,
        language=selected_language,
        wake_word=preferences.get("wake_word", "jarvis"),
        wake_word_enabled=preferences.get("wake_word_enabled", True) and not no_wake,
        voice_id=voice_id,
    )
    return runtime, preferences


@voice_app.command("once")
def voice_once(
    language: str = typer.Option(None, "--language", help="ru, en или auto"),
    no_wake: bool = typer.Option(False, "--no-wake"),
):
    """Записать один локальный.clip и распознать команду."""
    _setup_stdio()
    asyncio.run(_voice_once(language, no_wake))


async def _voice_once(language: str | None, no_wake: bool) -> None:
    runtime, _preferences = _voice_options(language, no_wake)
    try:
        text = await asyncio.to_thread(runtime.record_once)
        console.print(text or "Команда не распознана или wake word не услышан")
    except Exception as exc:
        console.print(f"[red]Микрофон/STT недоступен:[/] {exc}")
        raise typer.Exit(1) from exc


@voice_app.command("chat")
def voice_chat():
    """Непрерывный локальный микрофон с wake word и ответами агенту."""
    _setup_stdio()
    asyncio.run(_voice_chat())


async def _voice_chat() -> None:
    from jarvis import speech

    rt = await _build(with_llm=True, with_scheduler=False)
    runtime, preferences = _voice_options()
    loop = asyncio.get_running_loop()
    incoming: asyncio.Queue[str] = asyncio.Queue()

    def on_text(text: str) -> None:
        loop.call_soon_threadsafe(incoming.put_nowait, text)

    def on_error(message: str) -> None:
        loop.call_soon_threadsafe(console.print, f"[yellow]{message}[/]")

    runtime.on_text = on_text
    runtime.on_error = on_error
    runtime.on_interrupt = lambda: None
    runtime.start()
    console.print("Слушаю локально. Скажите 'Jarvis' или 'Джарвис'; Ctrl+C — остановить.")
    try:
        while True:
            text = await incoming.get()
            if rt.agent is None:
                console.print("AI Core не настроен; распознанный текст: " + text)
                continue
            answer = await rt.agent.handle(text, "voice-continuous")
            console.print(Panel(answer, title="Джарвис", border_style="magenta"))
            if preferences.get("tts_enabled", True):
                try:
                    await speech.speak(
                        answer,
                        preferences.get("tts_rate", 185),
                        profile=preferences.get("tts_voice", "calm"),
                        data_dir=rt.settings.data_dir,
                    )
                except Exception:
                    log.debug("Voice TTS unavailable", exc_info=True)
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        runtime.stop()
        await shutdown_runtime(rt)


@voice_app.command("id-install-model")
def voice_id_install_model():
    """Download the optional speaker model with a pinned SHA-256 check."""
    _setup_stdio()
    from jarvis.voice_id import VoiceID

    try:
        identifier = VoiceID(get_settings().data_dir)
        identifier.ensure_model(download=True)
        console.print("Voice ID model ready: " + str(identifier.model_path))
    except Exception as exc:
        console.print(f"[red]Модель не установлена:[/] {exc}")
        raise typer.Exit(1) from exc


@voice_app.command("id-enroll")
def voice_id_enroll():
    """Record three owner clips and create a local voiceprint."""
    _setup_stdio()
    asyncio.run(_voice_id_enroll())


async def _voice_id_enroll() -> None:
    from jarvis.voice_id import VoiceID, VoiceIDConfig
    from jarvis.voice_runtime import record_until_silence, wav_to_float

    identifier = VoiceID(get_settings().data_dir, VoiceIDConfig(enabled=True))
    clips = []
    try:
        for index in range(identifier.config.min_enrollment_clips):
            console.print(f"Запись {index + 1}/{identifier.config.min_enrollment_clips}: говорите естественно…")
            wav = await asyncio.to_thread(record_until_silence, max_seconds=20)
            clips.append(wav_to_float(wav))
        await asyncio.to_thread(identifier.enroll, clips)
        console.print("Voiceprint сохранён локально. Voice ID всё ещё не заменяет подтверждение.")
    except Exception as exc:
        console.print(f"[red]Enrollment не выполнен:[/] {exc}")
        raise typer.Exit(1) from exc


@voice_app.command("id-status")
def voice_id_status():
    """Показать состояние Voice ID без загрузки модели."""
    _setup_stdio()
    from jarvis.voice_id import VoiceID, VoiceIDConfig
    from jarvis.interfaces.preferences import load_preferences

    settings = get_settings()
    preferences = load_preferences(settings.data_dir)
    identifier = VoiceID(
        settings.data_dir,
        VoiceIDConfig(
            enabled=preferences.get("voice_id_enabled", False),
            threshold=float(preferences.get("voice_id_threshold", 0.55)),
        ),
    )
    console.print({
        "enabled": identifier.config.enabled,
        "enrolled": identifier.enrolled,
        "active": identifier.active,
    })


@voice_app.command("id-forget")
def voice_id_forget():
    """Удалить локальный voiceprint владельца."""
    _setup_stdio()
    if not Confirm.ask("Удалить зарегистрированный voiceprint?", default=False):
        return
    from jarvis.voice_id import VoiceID

    settings = get_settings()
    VoiceID(settings.data_dir).forget()
    console.print("Voiceprint удалён.")


# ============================ PILOT / VISION ============================


pilot_app = typer.Typer(help="Безопасное управление Windows с подтверждениями")
app.add_typer(pilot_app, name="pilot")


@pilot_app.command("run")
def pilot_run(task: str):
    """Выполнить ограниченный Pilot-сценарий с подтверждением каждого действия."""
    _setup_stdio()
    asyncio.run(_pilot_run(task))


async def _pilot_run(task: str) -> None:
    rt = await _build(with_llm=True, with_scheduler=False)
    try:
        if rt.pilot is None:
            from jarvis.pilot.engine import PilotEngine

            config = rt.config.pilot.model_copy(update={"enabled": True})
            engine = PilotEngine(llm=rt.llm, config=config, confirmer=_confirmer, audit=rt.audit)
        else:
            engine = rt.pilot
            engine.config.enabled = True
            engine.set_confirmer(_confirmer)
        result = await engine.run(task)
        console.print(f"[{result.status}] {result.message} (шагов: {result.steps})")
        if result.observations:
            console.print("Последнее наблюдение:")
            console.print(result.observations[-1][:4000])
    finally:
        await shutdown_runtime(rt)


@pilot_app.command("status")
def pilot_status():
    _setup_stdio()
    asyncio.run(_pilot_status())


async def _pilot_status() -> None:
    rt = await _build(with_llm=False, with_mcp=False, with_telegram=False, with_scheduler=False)
    try:
        if rt.pilot is None:
            console.print("Pilot отключён в assistant.yaml.")
        else:
            console.print(rt.pilot.status())
    finally:
        await shutdown_runtime(rt)


vision_app = typer.Typer(help="Локальный screen/camera OCR и optional multimodal Vision")
app.add_typer(vision_app, name="vision")


@vision_app.command("ocr")
def vision_ocr(active_window: bool = typer.Option(False, "--active-window")):
    """Сделать один снимок и распознать текст локально."""
    _setup_stdio()
    asyncio.run(_vision_ocr(active_window))


async def _vision_ocr(active_window: bool) -> None:
    from jarvis.vision.capture import capture_active_window, capture_screen, ocr_image

    image = capture_active_window() if active_window else capture_screen()
    console.print(ocr_image(image) or "Текст не распознан")


@vision_app.command("status")
def vision_status():
    _setup_stdio()
    asyncio.run(_vision_status())


async def _vision_status() -> None:
    rt = await _build(with_llm=False, with_mcp=False, with_telegram=False, with_scheduler=False)
    try:
        if rt.vision is None:
            console.print("Vision отключён в assistant.yaml.")
        else:
            settings = get_settings()
            console.print({
                "enabled": rt.config.vision.enabled,
                "local_only": rt.config.vision.local_only,
                "model_configured": bool(settings.vision_model),
                "endpoint_configured": bool(settings.vision_base_url),
            })
    finally:
        await shutdown_runtime(rt)


# ========================= PAIRED DEVICES =========================


devices_app = typer.Typer(help="Локальный pairing и права PC ↔ Android")
app.add_typer(devices_app, name="devices")


@devices_app.command("pair")
def devices_pair(
    base_url: str = typer.Option(..., "--base-url", help="HTTPS/VPN адрес ПК или http://127.0.0.1"),
    name: str = typer.Option("JARVIS PC", "--name"),
):
    """Создать pairing payload; токен показывается только локально."""
    _setup_stdio()
    asyncio.run(_devices_pair(base_url, name))


async def _devices_pair(base_url: str, name: str) -> None:
    rt = await _build(with_llm=False, with_mcp=False, with_telegram=False, with_scheduler=False)
    try:
        assert rt.device_manager is not None
        pairing = rt.device_manager.pair(base_url, name=name)
        console.print("Pairing payload содержит секрет. Передавайте его только владельцу телефона.")
        console.print(pairing.payload)
        if pairing.qr_data_url:
            console.print("QR доступен через devices api/pair; manual payload выше достаточен.")
    finally:
        await shutdown_runtime(rt)


@devices_app.command("status")
def devices_status():
    """Показать paired-устройства и их права без токенов."""
    _setup_stdio()
    asyncio.run(_devices_status())


async def _devices_status() -> None:
    rt = await _build(with_llm=False, with_mcp=False, with_telegram=False, with_scheduler=False)
    try:
        assert rt.device_manager is not None
        console.print(f"Pairing активен: {rt.device_manager.paired}")
        for record in rt.device_manager.status():
            console.print(
                f"{record['id']} | {record['name']} | commands={record['commands_allowed']} | "
                f"memory={record['memory_allowed']} | online={record['online']}"
            )
    finally:
        await shutdown_runtime(rt)


@devices_app.command("permissions")
def devices_permissions(
    device_id: str,
    commands: bool | None = typer.Option(None, "--commands/--no-commands"),
    memory: bool | None = typer.Option(None, "--memory/--no-memory"),
):
    """Явно выдать или отозвать права конкретного устройства."""
    _setup_stdio()
    asyncio.run(_devices_permissions(device_id, commands, memory))


async def _devices_permissions(device_id: str, commands: bool | None, memory: bool | None) -> None:
    rt = await _build(with_llm=False, with_mcp=False, with_telegram=False, with_scheduler=False)
    try:
        assert rt.device_manager is not None
        record = rt.device_manager.set_permissions(device_id, commands=commands, memory=memory)
        console.print(record.as_dict())
    finally:
        await shutdown_runtime(rt)


@devices_app.command("grant")
def devices_grant(device_id: str, fact_id: int, allow: bool = typer.Option(True, "--allow/--deny")):
    """Разрешить экспорт конкретного факта памяти на устройство."""
    _setup_stdio()
    asyncio.run(_devices_grant(device_id, fact_id, allow))


async def _devices_grant(device_id: str, fact_id: int, allow: bool) -> None:
    rt = await _build(with_llm=False, with_mcp=False, with_telegram=False, with_scheduler=False)
    try:
        assert rt.device_sync is not None
        await rt.device_sync.grant_fact(fact_id, device_id, allowed=allow)
        console.print(f"Доступ к факту {fact_id}: {'разрешён' if allow else 'запрещён'}")
    finally:
        await shutdown_runtime(rt)


@devices_app.command("unpair")
def devices_unpair():
    """Отозвать pairing и все права устройств."""
    _setup_stdio()
    asyncio.run(_devices_unpair())


async def _devices_unpair() -> None:
    if not Confirm.ask("Отозвать pairing и удалить все права устройств?", default=False):
        return
    rt = await _build(with_llm=False, with_mcp=False, with_telegram=False, with_scheduler=False)
    try:
        assert rt.device_manager is not None
        rt.device_manager.unpair()
        console.print("Pairing отозван.")
    finally:
        await shutdown_runtime(rt)


@devices_app.command("serve")
def devices_serve(
    host: str = typer.Option("127.0.0.1", "--host"),
    port: int = typer.Option(8765, "--port"),
    ssl_cert: str | None = typer.Option(None, "--ssl-cert", help="PEM certificate for direct VPN TLS"),
    ssl_key: str | None = typer.Option(None, "--ssl-key", help="PEM private key for direct VPN TLS"),
):
    """Запустить отдельный authenticated device server (не публичный API)."""
    _setup_stdio()
    asyncio.run(_devices_serve(host, port, ssl_cert, ssl_key))


async def _devices_serve(
    host: str, port: int, ssl_cert: str | None = None, ssl_key: str | None = None
) -> None:
    if host in {"", "0.0.0.0", "::", "[::]"}:
        console.print("[red]Публичное связывание запрещено. Используйте loopback или конкретный VPN interface.[/]")
        raise typer.Exit(1)
    if bool(ssl_cert) != bool(ssl_key):
        console.print("[red]Для TLS нужны оба файла: --ssl-cert и --ssl-key.[/]")
        raise typer.Exit(1)
    loopback = host in {"127.0.0.1", "localhost", "::1", "[::1]"}
    if not loopback and not ssl_cert:
        console.print(
            "[red]Удалённый device server требует TLS: укажите --ssl-cert/--ssl-key, "
            "либо оставьте loopback и используйте TLS reverse proxy.[/]"
        )
        raise typer.Exit(1)
    import uvicorn

    rt = await _build(with_llm=True)
    try:
        from jarvis.devices.server import create_device_app

        if rt.scheduler is not None:
            await rt.scheduler.start()
        application = create_device_app(rt)
        scheme = "https" if ssl_cert else "http"
        console.print(f"Device server: {scheme}://{host}:{port} (paired clients only)")
        config = uvicorn.Config(
            application,
            host=host,
            port=port,
            log_level="warning",
            ssl_certfile=ssl_cert,
            ssl_keyfile=ssl_key,
        )
        await uvicorn.Server(config).serve()
    finally:
        await shutdown_runtime(rt)


if __name__ == "__main__":
    app()
