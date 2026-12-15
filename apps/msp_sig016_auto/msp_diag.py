"""Generated deployment loader; canonical: apps/msp_diagnostics/bridge.py."""
import contextlib,hashlib,importlib.util,json,os,sys,time
from pathlib import Path
home=Path(os.environ.get('HERMES_HOME',str(Path.home()/'.hermes')))
implementation=Path(os.environ.get('MSP_DIAG_IMPLEMENTATION',str(home/'qrsite/diagnostics/journal.py')))
try:
 name='_msp_diagnostics_'+hashlib.sha256(str(implementation.resolve()).encode()).hexdigest()[:16]
 module=sys.modules.get(name)
 if module is None:
  spec=importlib.util.spec_from_file_location(name,implementation)
  if spec is None or spec.loader is None:raise ImportError('Diagnostic implementation unavailable')
  module=importlib.util.module_from_spec(spec);sys.modules[name]=module;spec.loader.exec_module(module)
 for symbol in ('traced','span','record_error','child_env','query','purge','clean'):globals()[symbol]=getattr(module,symbol)
 available=True
except Exception as failure:
 available=False
 try:
  p=home/'qrsite/diagnostics/journal.health.json';p.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
  p.write_text(json.dumps(dict(state='degraded',at=time.time(),error_type=type(failure).__name__))+'\n');p.chmod(0o600)
 except Exception:pass
 def traced(*args,**kwargs):
  def decorate(fn):return fn
  return decorate
 @contextlib.contextmanager
 def span(*args,**kwargs):yield {}
 def record_error(*args,**kwargs):pass
 def child_env():return {}
 def clean(*args,**kwargs):return {}
 def query(*args,**kwargs):raise RuntimeError('Diagnostics unavailable; check health file')
 def purge(*args,**kwargs):raise RuntimeError('Diagnostics unavailable; check health file')
