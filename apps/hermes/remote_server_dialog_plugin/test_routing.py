import asyncio
import importlib.util
from pathlib import Path
from types import SimpleNamespace as NS
import tempfile
import unittest
from unittest.mock import patch, AsyncMock

spec = importlib.util.spec_from_file_location('remote_dialog', Path(__file__).with_name('__init__.py'))
dialog = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dialog)


class RoutingTests(unittest.TestCase):
    def adapter(self):
        return NS(_is_reply_to_bot=lambda m: bool(m.reply_to_message and m.reply_to_message.from_user.id == 99),
                  _observe_bot_identity_from_message=lambda m: None,
                  _current_bot_username=lambda: 'our_bot',
                  _should_process_message=lambda m, **kw: True)

    def message(self, text=None, **overrides):
        values = dict(chat_id=int(dialog.CHAT), message_thread_id=int(dialog.THREAD),
                      from_user=NS(id=int(dialog.OWNER), is_bot=False), text=text,
                      caption=None, reply_to_message=None)
        values.update(overrides)
        return NS(**values)

    def test_exact_leading_mention(self):
        for text in ['@our_bot остатки', ' @OUR_BOT, продажи', '@our_bot\nанализ']:
            self.assertTrue(dialog.addressed(self.adapter(), self.message(text)))
        for text in ['остатки', 'вопрос @our_bot', '@our_bot_other остатки', '@other_bot остатки']:
            self.assertFalse(dialog.addressed(self.adapter(), self.message(text)))

    def test_cabinet_owner_plain_text_and_media_need_no_mention(self):
        adapter = self.adapter()
        for text in ('Привет', 'Проверь задачу', '/status', None):
            self.assertTrue(dialog.addressed(adapter, self.message(
                text, message_thread_id=1214)))
        for changes in (dict(from_user=NS(id=7, is_bot=False)),
                        dict(from_user=NS(id=int(dialog.OWNER), is_bot=True)),
                        dict(sender_chat=NS(id=int(dialog.CHAT))),
                        dict(forward_origin=object())):
            self.assertFalse(dialog.addressed(adapter, self.message(
                message_thread_id=1214, **changes)))

    def test_reply_to_bot_not_other_person_or_topic_root(self):
        own = NS(from_user=NS(id=99), forum_topic_created=None)
        other = NS(from_user=NS(id=88), forum_topic_created=None)
        root = NS(from_user=NS(id=99), forum_topic_created=object())
        self.assertTrue(dialog.addressed(self.adapter(), self.message(reply_to_message=own)))
        for parent in (other, root):
            self.assertFalse(dialog.addressed(self.adapter(), self.message(reply_to_message=parent)))

    def test_no_grants_to_other_users_bots_or_forwards(self):
        for changes in [dict(from_user=NS(id=7,is_bot=False)),
                        dict(from_user=NS(id=int(dialog.OWNER),is_bot=True)),
                        dict(forward_origin=object())]:
            self.assertFalse(dialog.addressed(self.adapter(), self.message('@our_bot остатки', **changes)))

    def test_voice_caption_can_address_bot(self):
        self.assertTrue(dialog.addressed(self.adapter(), self.message(None,caption='@our_bot проверь')))

    def test_questions_do_not_enter_parameter_form(self):
        for text in ['Сколько продаж?', 'почему вес 350 г?', 'покажи остатки',
                     '@our_bot какие размеры указаны', 'анализ самовыкупов', 'ответа поддержки нет']:
            self.assertFalse(dialog.parameter_reply(text))
        for text in ['ABC; длина=25 см; ширина=15 см; высота=5 см; вес=350 г; кабинеты=все',
                     'длина 25 см', '25x15x5, 350 г', 'обнови размеры ABC']:
            self.assertTrue(dialog.parameter_reply(text))

    def test_live_factory_gate_and_form_wrapper(self):
        from telegram.ext import ApplicationHandlerStop
        callback=AsyncMock()
        callback.__name__='reply'; callback.__module__='sig032_handlers_live_v5'
        form=NS(callback=callback)
        app=NS(handlers={-1003:[form]}, add_handler=lambda h,group: app.handlers.setdefault(group,[]).append(h),
               remove_handler=lambda h,group: app.handlers[group].remove(h))
        adapter=self.adapter()
        with tempfile.TemporaryDirectory() as tmp, patch('hermes_constants.get_hermes_home',return_value=Path(tmp)):
            # The production factory intentionally refuses other profile homes.
            dialog.wire_remote_dialog_v2(app, adapter)
            self.assertNotIn(-15000, app.handlers)
        with patch('hermes_constants.get_hermes_home',return_value=Path('/home/hermes/.hermes')), \
             patch.object(Path,'mkdir'),patch.object(Path,'write_text'):
            dialog.wire_remote_dialog_v2(app, adapter)
            dialog.wire_remote_dialog_v2(app, adapter)
        self.assertEqual(len(app.handlers[-15000]),1)
        self.assertFalse(adapter._should_process_message(self.message()))
        self.assertTrue(adapter._should_process_message(self.message('@our_bot вопрос')))
        self.assertTrue(adapter._should_process_message(self.message('Обычный вопрос', message_thread_id=1214)))
        self.assertFalse(adapter._should_process_message(self.message(
            'Обычный вопрос', message_thread_id=1214, from_user=NS(id=7, is_bot=False))))
        self.assertTrue(adapter._should_process_message(self.message(chat_id=42)))
        for thread in (999, None, 1):
            for text in ('@our_bot вопрос', '/status', 'обычный текст'):
                self.assertFalse(adapter._should_process_message(
                    self.message(text, message_thread_id=thread)))
        gate=app.handlers[-15000][0].callback
        for thread in (999, None, 1):
            for callback_query in (None, object()):
                with self.assertRaises(ApplicationHandlerStop):
                    asyncio.run(gate(NS(effective_message=self.message(
                        '@our_bot вопрос', message_thread_id=thread),
                        callback_query=callback_query), None))
        asyncio.run(gate(NS(effective_message=self.message(chat_id=42), callback_query=None), None))
        # A callback's effective_message is the bot-authored button card,
        # not an incoming user text; never suppress the existing approval path.
        asyncio.run(gate(NS(effective_message=self.message(),callback_query=object()),None))
        with self.assertRaises(ApplicationHandlerStop):
            asyncio.run(gate(NS(effective_message=self.message()),None))
        asyncio.run(gate(NS(effective_message=self.message('@our_bot вопрос')),None))
        asyncio.run(gate(NS(effective_message=self.message('Обычный вопрос', message_thread_id=1214),
                            callback_query=None), None))
        with self.assertRaises(ApplicationHandlerStop):
            asyncio.run(gate(NS(effective_message=self.message(
                'Обычный вопрос', message_thread_id=1214, from_user=NS(id=7, is_bot=False)),
                callback_query=None), None))
        asyncio.run(form.callback(NS(message=self.message('какие продажи?')),None))
        callback.assert_not_called()
        asyncio.run(form.callback(NS(message=self.message('длина 25 см')),None))
        callback.assert_awaited_once()


if __name__ == '__main__':
    unittest.main()
