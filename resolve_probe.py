"""Read-only Resolve initialization check. Run in a child process to contain DLL crashes."""
from pathlib import Path
import sys,json,os,traceback,argparse,ctypes
sys.path.insert(0,str(Path(__file__).resolve().parent))
from topaz_environment import configure_resolve

def check(config, connect=False):
    result={'python':sys.version,'executable':sys.executable,'resolve_lib':config.get('resolve_lib'),
            'resolve_modules':config.get('resolve_modules')}
    try:
        configure_resolve(config)
        result['python_home']=os.environ.get('PYTHONHOME')
        import DaVinciResolveScript as d
        if not os.path.samefile(d.__file__,config['resolve_lib']):
            raise RuntimeError('加载的脚本接口不是指定位置：'+str(d.__file__))
        result['loaded_library']=d.__file__;result['ok']=True
        if connect:
            resolve=d.scriptapp('Resolve');result['connected']=bool(resolve)
            if resolve:
                result['resolve_version']=resolve.GetVersionString()
                result['resolve_product']=resolve.GetProductName()
    except Exception as error:
        result.update(ok=False,error=str(error),traceback=traceback.format_exc())
    return result

if __name__=='__main__':
    ctypes.windll.kernel32.SetErrorMode(3)
    parser=argparse.ArgumentParser();parser.add_argument('--config',required=True);parser.add_argument('--connect',action='store_true');args=parser.parse_args()
    result=check(json.loads(Path(args.config).read_text(encoding='utf-8-sig')),args.connect)
    print(json.dumps(result,ensure_ascii=False),flush=True)
    sys.exit(0 if result['ok'] else 1)
