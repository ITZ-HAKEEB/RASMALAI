# =======================================================
# MUST JOIN / FORCE SUBSCRIBE
# Requires users to join the configured updates channel.
# =======================================================

import logging

from pyrogram import StopPropagation, filters
from pyrogram.enums import ChatMemberStatus, ParseMode
from pyrogram.errors import (
    ChannelInvalid,
    ChannelPrivate,
    ChatAdminRequired,
    PeerIdInvalid,
    UsernameInvalid,
    UsernameNotOccupied,
    UserNotParticipant,
)
from pyrogram.types import InlineKeyboardMarkup

import config
from VampireMusic import app
from VampireMusic.misc import SUDOERS
from VampireMusic.utils.ui import button

LOGGER = logging.getLogger(__name__)

MUST_JOIN_CHANNEL = (getattr(config, "MUST_JOIN_CHANNEL", "@JERRY_UPDATES") or "").strip()
JOIN_CHANNEL_URL = (
    f"https://t.me/{MUST_JOIN_CHANNEL.lstrip('@')}"
    if MUST_JOIN_CHANNEL.startswith("@")
    else getattr(config, "SUPPORT_CHANNEL", "https://t.me/JERRY_UPDATES")
)

_UNAVAILABLE_ERRORS = (
    ChatAdminRequired,
    ChannelPrivate,
    ChannelInvalid,
    PeerIdInvalid,
    UsernameInvalid,
    UsernameNotOccupied,
)
_warned_unavailable = False


def _is_member(member):
    if member.status in (
        ChatMemberStatus.OWNER,
        ChatMemberStatus.ADMINISTRATOR,
        ChatMemberStatus.MEMBER,
    ):
        return True
    return (
        member.status == ChatMemberStatus.RESTRICTED
        and bool(getattr(member, "is_member", False))
    )


async def check_membership(client, user_id: int) -> bool:
    global _warned_unavailable
    try:
        member = await client.get_chat_member(MUST_JOIN_CHANNEL, user_id)
        _warned_unavailable = False
        return _is_member(member)
    except UserNotParticipant:
        _warned_unavailable = False
        return False


def _join_keyboard():
    return InlineKeyboardMarkup(
        [
            [button("✚ JOIN CHANNEL", url=JOIN_CHANNEL_URL, style="success")],
            [button("✓ VERIFY JOIN", callback_data="mustjoin_verify", style="primary")],
        ]
    )


async def _send_join_prompt(message):
    text = (
        "<b>ᴠᴀᴍᴘɪʀᴇ ᴍᴜsɪᴄ — ᴍᴜsᴛ ᴊᴏɪɴ</b>\n\n"
        "Bot use karne se pehle hamara updates channel join karein.\n"
        "Join karne ke baad <b>VERIFY JOIN</b> dabayein."
    )
    photo = getattr(config, "START_IMG_URL", None)
    if photo:
        await message.reply_photo(
            photo=photo,
            caption=text,
            parse_mode=ParseMode.HTML,
            reply_markup=_join_keyboard(),
        )
    else:
        await message.reply_text(
            text,
            parse_mode=ParseMode.HTML,
            reply_markup=_join_keyboard(),
            disable_web_page_preview=True,
        )


def _log_unavailable(exc):
    global _warned_unavailable
    if not _warned_unavailable:
        _warned_unavailable = True
        LOGGER.warning(
            "Must-join check disabled temporarily for %s (%s). "
            "Add the bot as an administrator in that channel or set MUST_JOIN_CHANNEL empty to disable.",
            MUST_JOIN_CHANNEL,
            type(exc).__name__,
        )


@app.on_message(filters.incoming & filters.private, group=-1)
async def must_join_guard(client, message):
    if not MUST_JOIN_CHANNEL or not message.from_user or message.from_user.is_bot:
        return
    if message.from_user.id == config.OWNER_ID or message.from_user.id in SUDOERS:
        return
    try:
        if await check_membership(client, message.from_user.id):
            return
        await _send_join_prompt(message)
        await message.stop_propagation()
    except StopPropagation:
        raise
    except _UNAVAILABLE_ERRORS as exc:
        _log_unavailable(exc)
        return
    except Exception:
        LOGGER.exception("Must-join check failed for user %s", message.from_user.id)


@app.on_callback_query(filters.regex("^mustjoin_verify$"))
async def must_join_verify(client, query):
    if not MUST_JOIN_CHANNEL:
        await query.answer("Verified! Send /start to continue.", show_alert=True)
        return
    try:
        if await check_membership(client, query.from_user.id):
            await query.answer(
                "Verified! Now send /start again to use Vampire Music. ✅",
                show_alert=True,
            )
            try:
                await query.message.delete()
            except Exception:
                pass
        else:
            await query.answer(
                "You have not joined the updates channel yet. Join it, then verify again.",
                show_alert=True,
            )
    except _UNAVAILABLE_ERRORS as exc:
        _log_unavailable(exc)
        await query.answer("Must-join check skipped. Send /start to continue.", show_alert=True)
        try:
            await query.message.delete()
        except Exception:
            pass
    except Exception:
        LOGGER.exception("Must-join verification failed for user %s", query.from_user.id)
        await query.answer("Could not verify right now. Please try again.", show_alert=True)
