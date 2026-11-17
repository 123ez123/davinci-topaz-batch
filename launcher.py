"""Visible startup errors, including errors before the panel module loads."""
from pathlib import Path
import traceback, ctypes,sys,os,json
try:
    import topaz_batch
    topaz_batch.main()
except Exception as exc:
    log = Path(__file__).with_name('startup_error.log')
    diagnostics={'python':sys.version,'executable':sys.executable,'PYTHONHOME':os.environ.get('PYTHONHOME'),
                 'PYTHON3HOME':os.environ.get('PYTHON3HOME'),'RESOLVE_SCRIPT_LIB':os.environ.get('RESOLVE_SCRIPT_LIB')}
    log.write_text(json.dumps(diagnostics,ensure_ascii=False,indent=2)+'\n\n'+traceback.format_exc(), encoding='utf-8')
    guidance=('达芬奇脚本接口初始化失败。请保留此日志，使用启动修复工具检查内置运行库。' if 'fusionscript' in str(exc) else '请查看下方启动日志。')
    ctypes.windll.user32.MessageBoxW(0, f'{exc}\n\n{guidance}\n详细日志：{log}', 'Topaz 批量高清无法启动', 0x10)
