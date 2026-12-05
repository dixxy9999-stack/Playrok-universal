import asyncio

from aiogram import F, types, Router
from aiogram.filters import BaseFilter, Command, CommandObject
from aiogram.fsm.context import FSMContext
from packaging.version import Version

from __init__ import VERSION
from core.utils import restart
from core.bootreport import set_marker
from core import access

from .. import templates as templ
from ..helpful import throw_float_message, do_auth
from .setup import open_home


router = Router()


class OwnerPinMessage(BaseFilter):
    """Личка и ровно 4 цифры: остальные сообщения не перехватываем."""

    async def __call__(self, message: types.Message) -> bool:
        text = (message.text or "").strip()
        return message.chat.type == "private" and len(text) == 4 and text.isdigit()


def _log_owner_bound(user_id: int):
    print(f"[OK] Владелец успешно привязан (ID: {user_id})")


async def _bind_and_open_home(message: types.Message, state: FSMContext, user_id: int):
    await state.set_state(None)
    _log_owner_bound(user_id) # печать в CMD, без блокирующего ввода
    return await open_home(message, state, welcome=True)


@router.message(Command("start"))
async def handler_start(message: types.Message, state: FSMContext, command: CommandObject):
    private = message.chat.type == "private" # привязка владельца — только в личке с ботом
    args = (command.args or "").strip()

    if private: # способ 1: /start owner_<token>; способ 2: /start <pin>
        user_id = None
        if args.startswith(access.OWNER_PREFIX):
            user_id = access.claim_owner_by_token(message.from_user.id, args[len(access.OWNER_PREFIX):])
        elif args.isdigit():
            user_id = access.claim_owner_by_pin(message.from_user.id, args)
        if user_id is not None:
            return await _bind_and_open_home(message, state, user_id)

    if not access.has_access(message):
        return await do_auth(message, state)
    
    await state.set_state(None)
    await throw_float_message(
        state=state,
        message=message,
        text=templ.menu_text(),
        reply_markup=templ.menu_kb()
    )

    from updater import latest_release
    if latest_release and Version(VERSION) < Version(latest_release["tag_name"]): # GitHub мог не ответить при запуске
        await throw_float_message(
            state=state,
            message=message,
            text=templ.new_release_text(latest_release),
            reply_markup=templ.new_release_kb(),
            disable_web_page_preview=True,
            send=True
        )


@router.message(F.text, OwnerPinMessage())
async def handler_owner_pin(message: types.Message, state: FSMContext):
    """Способ 2: владелец просто пишет 4-значный PIN в чат боту."""
    user_id = access.claim_owner_by_pin(message.from_user.id, message.text)
    if user_id is None: # чужой/просроченный PIN — молча игнорируем, чтобы не ломать другие сценарии
        return
    return await _bind_and_open_home(message, state, user_id)


@router.message(Command("restart"))
async def handler_restart(message: types.Message, state: FSMContext):
    if not access.has_access(message):
        return await do_auth(message, state)
    
    await state.set_state(None)
    mess = await throw_float_message(
        state=state,
        message=message,
        text="🔄️ <b>Перезагружаю бота</b>, подождите...",
        reply_markup=templ.destroy_kb()
    )
    
    set_marker("restart", message.chat.id, mess.message_id if mess else None)
    restart(from_tg=True)