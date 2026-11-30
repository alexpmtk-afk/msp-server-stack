"""Native gateway handler test, using saved in-memory card and fake Telegram."""
import asyncio,importlib.util,json,sqlite3,tempfile,unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch,AsyncMock
from apps.msp_sig015_test.test_human_exception import HumanExceptionTests

class GatewayChoiceTests(unittest.TestCase):
    def test_native_click_consumes_one_choice_hides_both_buttons_and_never_calls_mcp(self):
        f=HumanExceptionTests();f.setUp()
        try:
            f.f.worker.cycle();row=f.decision()
            path=Path(__file__).parents[1]/'hermes/msp_sig015_choice_plugin/__init__.py'
            spec=importlib.util.spec_from_file_location('_test_sig015_plugin',path)
            self.assertTrue(path.exists(),'New native SIG015 choice plugin is missing')
            module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
            with tempfile.TemporaryDirectory() as tmp:
                db=Path(tmp)/'registry.sqlite3'
                with closing(sqlite3.connect(db)) as target:f.f.f.db.backup(target)
                settings=Path(tmp)/'settings.json';settings.write_text(json.dumps(dict(human_exception_decisions=True)))
                module.ROOT=Path(__file__).parent;module.DB=db;module.SETTINGS=settings;module.READY=Path(tmp)/'ready.json'
                app=SimpleNamespace(handlers={})
                def add(h,group):app.handlers.setdefault(group,[]).append(h)
                def remove(h,group):app.handlers[group].remove(h)
                app.add_handler=add;app.remove_handler=remove
                module.wire_sig015_choice_v1(app,None)
                module.wire_sig015_choice_v1(app,None)
                self.assertEqual(sum(len(h) for h in app.handlers.values()),1)
                self.assertEqual(json.loads(module.READY.read_text())['handler_count'],1)
                user=SimpleNamespace(id=639699477,is_bot=False,full_name='Алексей Паршин')
                msg=SimpleNamespace(chat_id=row['chat_id'],message_thread_id=row['thread_id'],message_id=row['message_id'])
                q=SimpleNamespace(id='callback-real-envelope-fixture',data='sig015choice:'+row['token']+':n',message=msg,from_user=user,
                    answer=AsyncMock(),edit_message_reply_markup=AsyncMock(return_value=SimpleNamespace(message_id=msg.message_id,chat_id=msg.chat_id,reply_markup=None)))
                update=SimpleNamespace(callback_query=q)
                from telegram.ext import ApplicationHandlerStop
                with self.assertRaises(ApplicationHandlerStop):asyncio.run(app.handlers[module.HANDLER_GROUP][0].callback(update,SimpleNamespace()))
                with closing(sqlite3.connect(db)) as check:
                    accepted=check.execute('SELECT answer,buttons_hidden,state FROM sig015_exception_decisions').fetchone()
                self.assertEqual(accepted,('n',1,'decided'))
                self.assertEqual(q.edit_message_reply_markup.await_count,1)
                self.assertEqual(f.f.removes,[])
        finally:f.tearDown()

if __name__=='__main__':unittest.main()
