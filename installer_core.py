"""Per-user offline install/update with bundled Python and verified FFmpeg archive."""
from pathlib import Path
import argparse, contextlib, hashlib, json, msvcrt, os, shutil, subprocess, sys, time, uuid, zipfile,tempfile
from topaz_environment import discover, metadata_ok, weights_ok, normalize_resolve, clean_path, PATH_KEYS

VERSION = '2.5.2'
FFMPEG_ARCHIVE = 'ffmpeg-9.0.2-essentials_build.zip'
FFMPEG_SHA256 = '60f467265b1e312373dbcd92200c2618a74850f98d3d078e94296bb3fa2047ba'
PAYLOAD = Path(__file__).resolve().parent
DEFAULT_ROOT = Path(os.environ['LOCALAPPDATA']) / 'DaVinciTopazBatch'
DEFAULT_MENU = Path(os.environ['APPDATA']) / 'Blackmagic Design/DaVinci Resolve/Support/Fusion/Scripts/Utility/Topaz Batch.lua'
FILES = ['topaz_batch.py', 'topaz_environment.py', 'launcher.py', 'resolve_probe.py', '使用说明.md', '安装说明.md']
LAUNCHER = '''-- DaVinciTopazBatch portable launcher v2.5.2 (per-user installation).
local root = os.getenv("LOCALAPPDATA") .. "\\\\DaVinciTopazBatch"
local python = root .. "\\\\runtime\\\\pythonw.exe"
local script = root .. "\\\\launcher.py"
local file = io.open(python, "rb")
if file then
    file:close()
    os.execute('start "" "' .. python .. '" "' .. script .. '"')
else
    print("Topaz 批量高清：请先运行一键安装器。")
end
'''

def emit(message):
    print(message, flush=True)

def write_json(path, value):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + '.tmp')
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    temp.replace(path)

def read_config(root):
    path = Path(root) / 'settings.json'
    return json.loads(path.read_text(encoding='utf-8-sig')) if path.exists() else {}

def model_ids(config):
    weights = Path(config.get('weights') or '.')
    cached = {p.name for ext in ('*.tz', '*.tz3') for p in weights.glob(ext) if p.stat().st_size > 0}
    result = []
    for file in Path(config.get('metadata') or '.').glob('*.json'):
        try: data = json.loads(file.read_text(encoding='utf-8-sig'))
        except (OSError, ValueError): continue
        if not isinstance(data, dict) or data.get('modelType') != 1 or not data.get('enabled'): continue
        prefix = f"{data.get('shortName')}-v{data.get('version')}-"
        if any(name.startswith(prefix) for name in cached): result.append(file.stem)
    runner = Path(config.get('topaz') or '.').parent / 'neuroserver/neuroserver.exe'
    if runner.is_file() and any((weights / 'models/slp26').glob('blob.*')): result.append('slp-2.6')
    return sorted(result)

def issues(config, need_ffmpeg=True):
    result = []
    if not config.get('resolve_lib') or not Path(config['resolve_lib']).is_file():
        if config.get('resolve_exe'):
            result.append('已找到 Resolve.exe，但缺少脚本接口 fusionscript.dll：' + str(config.get('resolve_dir', '')) + '。请修复这台电脑的 Resolve 安装。')
        else:
            result.append('未找到 Resolve 脚本接口。请选择 Resolve.exe、fusionscript.dll 或粘贴安装文件夹路径。当前路径：' + str(config.get('resolve_input') or '未指定'))
    for key, label in [('topaz', 'Topaz 安装位置')]:
        if not config.get(key) or not Path(config[key]).is_file(): result.append('未找到 ' + label)
    if not (Path(config.get('resolve_modules') or '.') / 'DaVinciResolveScript.py').is_file(): result.append('未找到 Resolve 开发脚本接口')
    if not metadata_ok(config.get('metadata')): result.append('未找到 Topaz 模型定义目录')
    if not weights_ok(config.get('weights')) or not model_ids(config): result.append('未找到可用的本地增强模型，请先在 Topaz 下载模型')
    if need_ffmpeg:
        for key in ('ffmpeg', 'ffprobe'):
            if not config.get(key) or not Path(config[key]).is_file(): result.append('未找到通用 ' + key)
    return result

def detect(root=DEFAULT_ROOT, overrides=None):
    config = discover(read_config(root), root)
    if overrides:
        for key in PATH_KEYS:
            if clean_path(overrides.get(key)): config[key] = clean_path(overrides[key])
        config = normalize_resolve(config)
    return {'config': config, 'issues': issues(config, False), 'models': model_ids(config),
            'needs_ffmpeg': not all(config.get(k) and Path(config[k]).is_file() for k in ('ffmpeg', 'ffprobe')),
            'target': str(root), 'version': VERSION}

def safe_extract(archive, destination):
    destination = Path(destination).resolve()
    with zipfile.ZipFile(archive) as z:
        for item in z.infolist():
            target = (destination / item.filename).resolve()
            if not target.is_relative_to(destination): raise RuntimeError('压缩包包含越界路径，已停止。')
        z.extractall(destination)

def install_bundled_ffmpeg(root, cancelled=lambda: None):
    archive = PAYLOAD / 'bundled' / FFMPEG_ARCHIVE
    cancelled()
    emit('校验内置 FFmpeg 离线包，无需联网下载…')
    if not archive.is_file():
        raise RuntimeError('缺少内置视频工具，请使用 v2.4.2 离线完整安装包，或选择已有的 FFmpeg。')
    digest = hashlib.sha256()
    with archive.open('rb') as source:
        while chunk := source.read(8 * 1024 * 1024):
            cancelled(); digest.update(chunk)
    if digest.hexdigest() != FFMPEG_SHA256:
        raise RuntimeError('内置 FFmpeg 校验失败，安装包可能损坏。请重新复制完整的离线安装包。')
    cancelled()
    emit('正在安装内置视频工具，不修改系统 PATH…')
    stage = root / ('ffmpeg-stage-' + uuid.uuid4().hex[:8])
    target = root / 'tools/ffmpeg'
    try:
        safe_extract(archive, stage)
        cancelled()
        executable = next(stage.glob('*/bin/ffmpeg.exe'))
        shutil.copytree(executable.parent.parent, target, dirs_exist_ok=True)
    finally:
        # Only remove this invocation's staging folder, never an installed tool or output.
        assert stage.resolve().is_relative_to(root.resolve()) and stage.name.startswith('ffmpeg-stage-')
        if stage.exists(): shutil.rmtree(stage)
    return str(target / 'bin/ffmpeg.exe'), str(target / 'bin/ffprobe.exe')

def validate_tools(config):
    for key in ('ffmpeg', 'ffprobe', 'topaz'):
        result = subprocess.run([config[key], '-version'], capture_output=True, timeout=25, creationflags=subprocess.CREATE_NO_WINDOW)
        if result.returncode: raise RuntimeError(f'{key} 无法运行，请检查安装或缺失的 DLL。')
    filters = subprocess.run([config['topaz'], '-hide_banner', '-filters'], capture_output=True, timeout=25, creationflags=subprocess.CREATE_NO_WINDOW)
    if b'tvai_up' not in filters.stdout + filters.stderr: raise RuntimeError('所选程序不包含 Topaz 增强引擎，请选择 Topaz 自带的 ffmpeg.exe。')

def validate_resolve(config, python=None, connect=False):
    executable=Path(python) if python else PAYLOAD/'runtime/python.exe'
    with tempfile.TemporaryDirectory(prefix='TopazResolveCheck_') as directory:
        request=Path(directory)/'request.json';write_json(request,config)
        command=[str(executable),str(PAYLOAD/'resolve_probe.py'),'--config',str(request)]
        if connect:command.append('--connect')
        environment=dict(os.environ,PYTHONIOENCODING='utf-8')
        try: process=subprocess.run(command,capture_output=True,text=True,encoding='utf-8',errors='replace',env=environment,timeout=25,creationflags=subprocess.CREATE_NO_WINDOW)
        except subprocess.TimeoutExpired as error:raise RuntimeError('Resolve 脚本接口检查超时，未继续安装。') from error
        try:result=json.loads(process.stdout)
        except ValueError:result={'ok':False,'error':f'接口检查进程退出码 {process.returncode}：{process.stderr[-2500:]}'}
        if process.returncode or not result.get('ok'):
            raise RuntimeError('Resolve 脚本接口初始化未通过：'+str(result.get('error','未知错误'))+'\n'+str(result.get('traceback','')))
        return result

def verify_payload():
    manifest = json.loads((PAYLOAD / 'payload_manifest.json').read_text(encoding='utf-8'))
    for name, digest in manifest.items():
        path = (PAYLOAD / name).resolve()
        if not path.is_relative_to(PAYLOAD) or not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise RuntimeError('安装文件损坏或不完整：' + name)

def install(config, download=False, root=DEFAULT_ROOT, menu=DEFAULT_MENU, legacy=True, cancel_path=None):
    root, menu = Path(root).resolve(), Path(menu).resolve()
    config = normalize_resolve(config)
    def cancelled():
        if cancel_path and Path(cancel_path).exists(): raise RuntimeError('已取消安装；现有面板和队列保留。')
    cancelled()
    verify_payload()
    problems = issues(config, False)
    if problems: raise RuntimeError('\n'.join(problems))
    root.mkdir(parents=True, exist_ok=True)
    lock_path = root / 'panel.lock'
    with lock_path.open('a+b') as lock:
        lock.seek(0)
        try: msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError: raise RuntimeError('高清面板正在运行，请先关闭面板再安装；不需要关闭达芬奇。')
        try:
            emit('检查内置 Python 与 Resolve 脚本接口的实际初始化…')
            check=validate_resolve(config)
            write_json(root/'resolve_check.json',check)
            if not all(config.get(k) and Path(config[k]).is_file() for k in ('ffmpeg', 'ffprobe')):
                if not download: raise RuntimeError('缺少通用 FFmpeg，请勾选安装内置视频工具，或手动选择已有工具。')
                config['ffmpeg'], config['ffprobe'] = install_bundled_ffmpeg(root, cancelled)
            problems = issues(config)
            if problems: raise RuntimeError('\n'.join(problems))
            emit('校验本机 Topaz 和视频工具…'); validate_tools(config)
            cancelled()
            token = time.strftime('%Y%m%d_%H%M%S') + '_' + uuid.uuid4().hex[:6]
            backup = root / 'installer_backups' / token
            backup.mkdir(parents=True)
            for name in FILES + ['settings.json', 'install_manifest.json']:
                old = root / name
                if old.exists(): shutil.copy2(old, backup / name)
            if menu.exists(): shutil.copy2(menu, backup / 'previous_user_menu.lua')
            emit('安装面板和独立 Python 运行库…')
            runtime = root / 'runtime'
            if not runtime.exists():
                shutil.copytree(PAYLOAD / 'runtime', runtime)
            else:
                # A stale ticker may still be exiting after the main window closes.
                for attempt in range(5):
                    try: shutil.copytree(PAYLOAD / 'runtime', runtime, dirs_exist_ok=True); break
                    except PermissionError:
                        if attempt == 4: raise RuntimeError('运行库仍在使用中，请等待数秒后重试。')
                        time.sleep(.5)
            changed = []
            try:
                for name in FILES:
                    if (PAYLOAD / name).exists():
                        shutil.copy2(PAYLOAD / name, root / name); changed.append(name)
                write_json(root / 'settings.json', config); changed.append('settings.json')
                menu.parent.mkdir(parents=True, exist_ok=True)
                menu.write_text(LAUNCHER, encoding='utf-8')
                if legacy:
                    old_menu = Path(os.environ['PROGRAMDATA']) / 'Blackmagic Design/DaVinci Resolve/Fusion/Scripts/Utility/Topaz Batch.lua'
                    if old_menu.exists() and 'DaVinciTopazBatch' in old_menu.read_text(encoding='utf-8-sig', errors='replace'):
                        try:
                            shutil.copy2(old_menu, backup / 'previous_system_menu.lua'); old_menu.write_text(LAUNCHER, encoding='utf-8')
                        except PermissionError: emit('旧的全用户菜单不可写；新的用户菜单已安装。')
                write_json(root / 'install_manifest.json', {'version': VERSION, 'menu': str(menu), 'root': str(root), 'backup': str(backup), 'runtime': 'Python 3.14.10 x64'})
            except Exception:
                for name in changed:
                    if (backup / name).exists(): shutil.copy2(backup / name, root / name)
                    else: (root / name).unlink(missing_ok=True)
                if (backup / 'previous_user_menu.lua').exists(): shutil.copy2(backup / 'previous_user_menu.lua', menu)
                elif menu.exists() and menu.read_text(encoding='utf-8') == LAUNCHER: menu.unlink()
                raise
            emit('安装完成。现有队列、输出文件和备份均保留。')
            emit('在达芬奇打开：工作区 → 脚本 → Utility → Topaz Batch。首次安装后可能需要重启达芬奇刷新菜单。')
        finally:
            lock.seek(0); msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
    return {'root': str(root), 'menu': str(menu), 'models': model_ids(config), 'version': VERSION}

def cli():
    parser = argparse.ArgumentParser(); parser.add_argument('--detect', action='store_true'); parser.add_argument('--input'); parser.add_argument('--root', default=str(DEFAULT_ROOT)); parser.add_argument('--menu', default=str(DEFAULT_MENU)); parser.add_argument('--no-legacy', action='store_true')
    args = parser.parse_args()
    if args.detect:
        request = json.loads(Path(args.input).read_text(encoding='utf-8-sig')) if args.input else {}
        print(json.dumps(detect(Path(args.root), request.get('config')), ensure_ascii=False)); return
    request = json.loads(Path(args.input).read_text(encoding='utf-8-sig'))
    install(request['config'], request.get('download', False), Path(args.root), Path(args.menu), not args.no_legacy, request.get('cancel_path'))

if __name__ == '__main__':
    try: cli()
    except Exception as exc:
        print('安装未完成：' + str(exc), file=sys.stderr, flush=True); sys.exit(1)
