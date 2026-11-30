"""Narrow, live-loadable dialog routing; no credentials, polling or business writes."""
import functools
import hashlib
import json
import os
from pathlib import Path
import re

CHAT = '-1002485321031'
THREAD = '758'
CABINET_THREAD = '1214'
OWNER = '639699477'


def in_topic(message):
    return (str(getattr(message, 'chat_id', '')) == CHAT
            and str(getattr(message, 'message_thread_id', '')) in (THREAD, CABINET_THREAD))


def addressed(adapter, message):
    if not in_topic(message) or getattr(message, 'sender_chat', None):
        return False
    sender = getattr(message, 'from_user', None)
    if not sender or str(getattr(sender, 'id', '')) != OWNER or getattr(sender, 'is_bot', False):
        return False
    if getattr(message, 'forward_origin', None) or getattr(message, 'forward_date', None):
        return False
    if str(getattr(message, 'message_thread_id', '')) == CABINET_THREAD:
        return True
    parent = getattr(message, 'reply_to_message', None)
    topic_root = parent and getattr(parent, 'forum_topic_created', None)
    if parent and not topic_root and adapter._is_reply_to_bot(message):
        return True
    adapter._observe_bot_identity_from_message(message)
    name = (adapter._current_bot_username() or '').lstrip('@')
    text = getattr(message, 'text', None) or getattr(message, 'caption', None) or ''
    return bool(name and re.match(r'^\s*@' + re.escape(name) + r'(?![\w])', text, re.I))


def parameter_reply(text):
    """Only parameter submissions belong to the existing dimensions form handler.

    A question, including one quoting measurements, is not permission to update.
    Malformed parameter submissions retain the form's existing validation.
    """
    text = re.sub(r'^\s*@\w+\s*', '', text or '').strip()
    if '?' in text or re.match(
            r'^(?:почему|зачем|как\b|что\b|како\w*|каки\w*|сколько|где\b|когда\b|'
            r'покажи|проверь|найди|посчитай|расскажи|проанализируй|можешь|есть\s+ли|нужно\s+ли)',
            text, re.I):
        return False
    return bool(re.search(
        r'(?:длина|ширина|высота|вес)\s*[:=\-]?\s*\d|\d\s*(?:см|мм|кг|г)\b|'
        r'\d+\s*[xх×*]\s*\d+|\b(?:обнови|исправь|установи)\w*\b', text, re.I))


def wire_remote_dialog_v4(application, adapter):
    from telegram import Update
    from telegram.ext import ApplicationHandlerStop, TypeHandler
    from hermes_constants import get_hermes_home

    # Re-readable proof belongs to this profile, not a different bot/profile.
    home = get_hermes_home()
    if home.resolve() != Path('/home/hermes/.hermes').resolve():
        return
    if not hasattr(adapter, '_remote_dialog_original_should_process'):
        adapter._remote_dialog_original_should_process = adapter._should_process_message
    original_should_process = adapter._remote_dialog_original_should_process

    def should_process(message, *, is_command=False):
        if str(getattr(message, 'chat_id', '')) == CHAT:
            if in_topic(message):
                return addressed(adapter, message)
            return False
        return original_should_process(message, is_command=is_command)

    adapter._should_process_message = should_process

    async def remote_address_gate(update, context):
        message = getattr(update, 'effective_message', None)
        if (message is not None and str(getattr(message, 'chat_id', '')) == CHAT
                and not in_topic(message)):
            # Deny every topic except 758 and 1214, including commands/buttons.
            raise ApplicationHandlerStop
        if getattr(update, 'callback_query', None) is not None:
            return  # Existing Yes/No buttons authenticate their own click source.
        if message is not None and in_topic(message) and not addressed(adapter, message):
            # Registry observer (-20000) still captures feedback first. No agent,
            # custom action, media download or acknowledgement for ordinary chatter.
            raise ApplicationHandlerStop

    for handler in list(application.handlers.get(-15000, [])):
        callback = getattr(handler, 'callback', None)
        if getattr(callback, '__name__', '') == 'remote_address_gate':
            application.remove_handler(handler, group=-15000)
    application.add_handler(TypeHandler(Update, remote_address_gate), group=-15000)

    wrapped = 0
    for handler in application.handlers.get(-1003, []):
        callback = handler.callback
        if getattr(getattr(callback, '__code__', None), 'co_name', '') == 'form_or_dialog':
            callback = callback.__wrapped__
        original = getattr(callback, '__wrapped__', callback)
        if (getattr(original, '__name__', '') != 'reply'
                or 'sig032' not in str(getattr(original, '__module__', ''))):
            continue

        @functools.wraps(callback)
        async def form_or_dialog(update, context, _callback=callback):
            message = getattr(update, 'message', None)
            if (message is not None and in_topic(message)
                    and not parameter_reply(getattr(message, 'text', None))):
                return None
            return await _callback(update, context)

        handler.callback = form_or_dialog
        wrapped += 1

    proof = dict(pid=os.getpid(), revision=4, chat_id=CHAT, thread_id=THREAD, owner_user_id=OWNER,
                 trigger='reply_to_own_bot_or_leading_username', sig032_forms_wrapped=wrapped,
                 cabinet_thread_id=CABINET_THREAD, cabinet_trigger='every_owner_message',
                 allowed_thread_ids=[THREAD, CABINET_THREAD],
                 runtime_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                 gate_count=len(application.handlers.get(-15000, [])),
                 other_topics_blocked=True, other_chats_unchanged=True, new_polling=False)
    from hermes_cli.plugins import get_plugin_manager
    admissions = [fn for fn in get_plugin_manager().iter_hook_callbacks('pre_gateway_dispatch')
                  if getattr(fn, '__name__', '') == 'admit'
                  and 'telegram_long_tasks' in getattr(fn, '__module__', '')]
    proof['long_task_hooks'] = len(admissions)
    proof['long_task_topic_and_quote_support'] = bool(admissions) and all(
        'thread_ids_by_chat' in fn.__code__.co_consts
        and 'reply_to_text' in fn.__code__.co_consts for fn in admissions)
    proof['bot_username'] = adapter._current_bot_username()
    path = home / 'remote-server-dialog'
    path.mkdir(mode=0o700, exist_ok=True)
    (path / 'native-attached.json').write_text(json.dumps(proof))


# Keep old callers compatible; registration uses a new factory identity so
# supported native rewiring replaces an already-installed v2 gate.
wire_remote_dialog_v2 = wire_remote_dialog_v4
wire_remote_dialog_v3 = wire_remote_dialog_v4


def register(ctx):
    ctx.register_platform_handler('telegram', wire_remote_dialog_v4)
