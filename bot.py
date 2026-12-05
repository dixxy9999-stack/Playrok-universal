import os
import sys
import asyncio
import traceback
from threading import Thread
from colorama import Fore, init as init_colorama
from logging import getLogger

from __init__ import ACCENT_COLOR, VERSION
from core.utils import (
    set_title, 
    setup_logger, 
    install_requirements, 
    patch_requests, 
    init_main_loop, 
    acquire_instance_lock
)
from core.modules import get_modules
from core.handlers import call_bot_event
from core import bootreport
from core.startup import (
    diagnose,
    enter_setup_mode,
    start_modules,
    start_telegram_bot,
    start_playerok_bot
)
from updater import (
    check_for_updates, 
    check_new_releases_task
)
from utils import configure_config, prompt_owner_code


logger = getLogger("universal")

try:
    main_loop = asyncio.get_running_loop()
except RuntimeError:
    main_loop = asyncio.new_event_loop()
    asyncio.set_event_loop(main_loop)

# патч colorama: на Linux без TTY (запуск через systemd или os.execv)
# winterm=None и colorama падает в convert_osc -> set_title
# патчим convert_osc напрямую чтобы это работало при любом способе запуска
import colorama.ansitowin32 as _a32
if not sys.stdout.isatty():
    class _FakeWinTerm:
        def set_title(self, t): pass
        def set_cursor_position(self, *a, **k): pass
        def set_foreground(self, *a, **k): pass
        def set_background(self, *a, **k): pass
        def reset_all(self, *a, **k): pass
        def style(self, *a, **k): pass
    _a32.winterm = _FakeWinTerm()
    _orig_osc = _a32.AnsiToWin32.convert_osc
    def _safe_osc(self, text):
        try: return _orig_osc(self, text)
        except (AttributeError, TypeError): return text
    _a32.AnsiToWin32.convert_osc = _safe_osc

init_colorama()
init_main_loop(main_loop)

# старые CMD (cp1251/cp866) падают на эмодзи — меняем символ на «?» вместо падения потока
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass


async def clear_logs_task():
    from settings import Settings as sett
    
    path = "logs/latest.log"
    while True:
        if os.path.exists(path):
            file_size_bytes = os.path.getsize(path)
            file_size_mb = file_size_bytes / (1024 * 1024)
            
            config = sett.get("config")
            if file_size_mb > config["logs"]["max_file_size"]:
                with open(path, 'w'):
                    pass
        await asyncio.sleep(30)


def show_panel(title: str, body: str, color: str):
    try:
        from core.console import print_panel
        print_panel(title, body, color, width=72)
    except Exception: # rich ещё не установлен или сам и упал — пишем как есть
        print(f"\n{title}\n{body}\n")


OWNER_BIND_TIMEOUT = 600 # сколько секунд ждём код в CMD, потом просто продолжаем запуск


def start_owner_binding():
    """Читает двузначный код из CMD в отдельном потоке и не блокирует asyncio-цикл."""
    from core.access import get_signed_users

    if get_signed_users(): # владелец уже есть — ввод не нужен
        return None

    bound = asyncio.Event()

    def worker():
        # печатает приглашение, ждёт код в CMD, сохраняет владельца и печатает [OK]
        if prompt_owner_code() is not None:
            main_loop.call_soon_threadsafe(bound.set) # будим главный цикл из потока

    Thread(target=worker, daemon=True).start()
    return bound


def wait_owner_binding():
    """Ждёт привязку владельца в главном потоке, затем отпускает запуск дальше."""
    bound = start_owner_binding()
    if bound is None:
        return
    try:
        main_loop.run_until_complete(asyncio.wait_for(bound.wait(), OWNER_BIND_TIMEOUT))
    except asyncio.TimeoutError:
        print(f"[!] Владелец не привязан за {OWNER_BIND_TIMEOUT} сек — продолжаю запуск.")


if __name__ == "__main__":
    running_pid = acquire_instance_lock()
    if running_pid is not None:
        show_panel(
            f"{Fore.LIGHTRED_EX}■ Бот уже запущен",
            f"Playerok Universal из этой папки уже работает в другом окне{f' (процесс {running_pid})' if running_pid else ''}. "
            f"Закройте это окно — если запустить одного бота дважды, заказы и сообщения будут обрабатываться по два раза.\n\n"
            f"{Fore.LIGHTBLACK_EX}Если бот на самом деле не запущен — завершите зависший процесс python и попробуйте снова.",
            "red"
        )
        sys.exit(1)

    try:
        install_requirements("requirements.txt") # установка недостающих зависимостей, если таковые есть
        patch_requests()
        setup_logger()
        bootreport.start_capture()
        
        set_title(f"Playerok Universal v{VERSION} by @Sergeimel1")
        from core.console import print_panel
        print_panel(
            f"{ACCENT_COLOR}Playerok Universal {Fore.LIGHTWHITE_EX}v{VERSION} {Fore.LIGHTBLACK_EX}· by {Fore.LIGHTYELLOW_EX}@Sergeimel1",
            [
                ("GitHub", "github.com/dixxy9999-stack/Playrok-universal"),
                ("Новости", "t.me/playerokplagin"),
                ("Плагины", "t.me/FDEVPlugins_bot")
            ],
            color="yellow",
            width=72
        )
        
        check_for_updates()
        configure_config() # в консоли — только подключение к Telegram, остальное настраивается в самом ТГ-боте

        logger.info(f"{Fore.LIGHTYELLOW_EX}Проверяю подключение к Playerok...")
        problem = diagnose()
        if problem: # Playerok не подключается — поднимаем один ТГ-бот, чинить будем там
            main_loop.run_until_complete(start_telegram_bot())
            wait_owner_binding() # привязка владельца: ждём двузначный код в CMD
            enter_setup_mode(problem)
        else:
            start_modules()
            main_loop.run_until_complete(start_telegram_bot())
            wait_owner_binding() # привязка владельца: ждём двузначный код в CMD
            main_loop.run_until_complete(start_playerok_bot())
            asyncio.run(call_bot_event("ON_INIT"))
            Thread(target=bootreport.send_report, args=(get_modules(),), daemon=True).start()

        main_loop.create_task(clear_logs_task())
        main_loop.create_task(check_new_releases_task())
        
        main_loop.run_forever()
    except Exception as e:
        trace = traceback.format_exc()
        traceback.print_exc()
        show_panel(
            f"{Fore.LIGHTRED_EX}■ Бот словил непредвиденную ошибку и был выключен",
            f"Если не получается решить проблему самому — напишите разработчику:\n"
            f"{Fore.LIGHTWHITE_EX}https://t.me/Sergeimel1 {Fore.LIGHTBLACK_EX}(CTRL + Клик ЛКМ)",
            "red"
        )
        bootreport.notify_crash(trace)
    except KeyboardInterrupt:
        show_panel(f"{Fore.YELLOW}Работа бота остановлена", f"{Fore.LIGHTBLACK_EX}Вы нажали Ctrl + C", "yellow")