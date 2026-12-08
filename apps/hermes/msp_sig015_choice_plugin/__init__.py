"""Native owner-only SIG015 callbacks on the existing Hermes Telegram bot."""
import asyncio,hashlib,importlib,json,os,sqlite3,sys,types
from contextlib import closing
from datetime import datetime,timezone
from pathlib import Path

ROOT=Path('/home/hermes/.local/share/msp/sig015-test')
DB=Path('/opt/mcp/data/msp/msp_signal_registry.sqlite3')
SETTINGS=ROOT/'settings.json'
READY=ROOT/'human-choice-gateway-ready.json'
HANDLER_GROUP=-17815

def _module():
    name='_sig015_choice_runtime'
    package=types.ModuleType(name);package.__path__=[str(ROOT)]
    sys.modules[name]=package
    for child in ('human_exception','worker'):sys.modules.pop(name+'.'+child,None)
    return importlib.import_module(name+'.human_exception')

def accept_click(module,query):
    if json.loads(SETTINGS.read_text()).get('human_exception_decisions') is not True:return False
    m=query.message;u=query.from_user
    if m is None or u is None:return False
    with closing(sqlite3.connect(DB.as_uri()+'?mode=rw',uri=True,timeout=30)) as db:
        db.row_factory=sqlite3.Row;db.execute('PRAGMA synchronous=FULL')
        return module.accept(db,data=query.data,actor=u.id,name=u.full_name,is_bot=u.is_bot,
            chat=m.chat_id,thread=getattr(m,'message_thread_id',None),message=m.message_id,
            at=datetime.now(timezone.utc).isoformat())

def record_hidden(module,query):
    with closing(sqlite3.connect(DB.as_uri()+'?mode=rw',uri=True,timeout=30)) as db:
        token=query.data.split(':')[1]
        with db:
            db.execute("UPDATE sig015_exception_decisions SET buttons_hidden=1 WHERE token=? AND state='decided' AND actor_id=? AND message_id=?",(token,query.from_user.id,query.message.message_id))
            module.event(db,token,'buttons_hidden_by_gateway',datetime.now(timezone.utc).isoformat(),dict(message_id=query.message.message_id))

def wire_sig015_choice_v1(application,adapter):
    from hermes_constants import get_hermes_home
    from telegram import Update
    from telegram.ext import TypeHandler,ApplicationHandlerStop
    if get_hermes_home().resolve()!=Path('/home/hermes/.hermes').resolve():return
    module=_module()
    for group,handlers in list(application.handlers.items()):
        for handler in list(handlers):
            if group==HANDLER_GROUP and getattr(getattr(handler,'callback',None),'__name__','')=='sig015_human_choice':application.remove_handler(handler,group=group)
    async def sig015_human_choice(update,context):
        q=getattr(update,'callback_query',None)
        if not q or not isinstance(q.data,str) or not q.data.startswith(module.PREFIX):return
        try:
            accepted=await asyncio.to_thread(accept_click,module,q)
            await q.answer('Решение принято. Проверяю результат.' if accepted else 'Кнопка уже использована, не принадлежит вам или недействительна.')
            if accepted:
                try:
                    result=await q.edit_message_reply_markup(reply_markup=None)
                    if (getattr(result,'message_id',None)==q.message.message_id and getattr(result,'chat_id',None)==q.message.chat_id
                        and getattr(result,'reply_markup',None) is None):await asyncio.to_thread(record_hidden,module,q)
                except Exception:
                    pass  # The same worker reconciles keyboard removal before any mutation.
        finally:raise ApplicationHandlerStop
    application.add_handler(TypeHandler(Update,sig015_human_choice,block=True),group=HANDLER_GROUP)
    receipt=dict(pid=os.getpid(),rule=module.RULE,handler='wire_sig015_choice_v1',
        handler_count=sum(getattr(getattr(h,'callback',None),'__name__','')=='sig015_human_choice' for h in application.handlers.get(HANDLER_GROUP,[])),
        model_calls=False,second_poller=False,mutation_in_callback=False,
        plugin_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        module_sha256=hashlib.sha256((ROOT/'human_exception.py').read_bytes()).hexdigest(),at=datetime.now(timezone.utc).isoformat())
    tmp=READY.with_suffix('.tmp');tmp.write_text(json.dumps(receipt,ensure_ascii=False,indent=2));os.replace(tmp,READY)

def register(ctx):ctx.register_platform_handler('telegram',wire_sig015_choice_v1)
