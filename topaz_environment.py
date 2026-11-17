"""Windows installation discovery. No rendering, downloads or Resolve mutations."""
from pathlib import Path
import json, os, re, shutil, winreg

PATH_KEYS = ('topaz', 'ffmpeg', 'ffprobe', 'metadata', 'weights', 'resolve_lib', 'resolve_modules')

def clean_path(value):
    return os.path.expandvars(str(value or '').strip().strip('"'))

def executable_from_registry(value):
    match = re.match(r'^\s*(?:"([^"\r\n]+\.exe)"|(.+?\.exe)(?=,|\s|$))', str(value or ''), re.I)
    return clean_path(next((v for v in match.groups() if v), '')) if match else ''

def fixed_drives():
    import ctypes
    return [Path(f'{letter}:/') for letter in 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'
            if ctypes.windll.kernel32.GetDriveTypeW(f'{letter}:\\') == 3]

def resolve_components(hint):
    """Accept a directory, Resolve.exe or the actual fusionscript.dll, never an arbitrary file."""
    raw = clean_path(hint)
    if not raw: return '', '', ''
    path = Path(raw)
    if path.is_dir(): directory = path
    elif path.name.lower() in ('resolve.exe', 'fusionscript.dll'): directory = path.parent
    else: return '', '', ''
    executable = first_file([directory / 'Resolve.exe'])
    library = first_file([directory / 'fusionscript.dll', directory / 'Fusion/fusionscript.dll'])
    return executable, library, str(directory)

def normalize_resolve(config, hint=None):
    result = dict(config)
    raw = clean_path(result.get('resolve_lib') if hint is None else hint)
    executable, library, directory = resolve_components(raw)
    result['resolve_input'] = raw
    result['resolve_exe'] = executable
    result['resolve_dir'] = directory
    result['resolve_lib'] = library
    modules = [result.get('resolve_modules')]
    if directory:
        modules += [str(Path(directory) / suffix) for suffix in
                    ('Support/Developer/Scripting/Modules', 'Developer/Scripting/Modules')]
    api = os.environ.get('RESOLVE_SCRIPT_API')
    if api: modules += [str(Path(api) / 'Modules')]
    modules += [str(Path(os.environ.get('PROGRAMDATA', r'C:\ProgramData')) /
                   'Blackmagic Design/DaVinci Resolve/Support/Developer/Scripting/Modules')]
    result['resolve_modules'] = next((str(Path(p)) for p in modules if p and
                                     (Path(p) / 'DaVinciResolveScript.py').is_file()), '')
    return result

def registry_paths():
    result = {'topaz': [], 'weights': [], 'resolve': []}
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            for location in (r'SOFTWARE\Blackmagic Design\DaVinci Resolve',
                             r'SOFTWARE\BlackmagicDesign\DaVinci Resolve',
                             r'SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\Resolve.exe'):
                try:
                    with winreg.OpenKey(hive, location, 0, winreg.KEY_READ | view) as key:
                        for field in ('InstallLocation', 'InstallDir', 'Path', ''):
                            try:
                                value = clean_path(winreg.QueryValueEx(key, field)[0])
                                if value: result['resolve'].append(value)
                            except OSError: pass
                except OSError: pass
            for product in ('Topaz Video', 'Topaz Video AI'):
                try:
                    with winreg.OpenKey(hive, 'SOFTWARE\\Topaz Labs LLC\\' + product, 0, winreg.KEY_READ | view) as key:
                        for field, dest in (('InstallDir', 'topaz'), ('ModelDir', 'weights')):
                            try: result[dest].append(str(winreg.QueryValueEx(key, field)[0]))
                            except OSError: pass
                except OSError: pass
            try:
                with winreg.OpenKey(hive, r'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall', 0, winreg.KEY_READ | view) as parent:
                    for index in range(winreg.QueryInfoKey(parent)[0]):
                        try:
                            with winreg.OpenKey(parent, winreg.EnumKey(parent, index)) as key:
                                name = str(winreg.QueryValueEx(key, 'DisplayName')[0])
                                if 'DaVinci Resolve' in name or 'Topaz Video' in name:
                                    dest = 'resolve' if 'DaVinci' in name else 'topaz'
                                    try: result[dest].append(str(winreg.QueryValueEx(key, 'InstallLocation')[0]))
                                    except OSError: pass
                                    try:
                                        executable = executable_from_registry(winreg.QueryValueEx(key, 'DisplayIcon')[0])
                                        if executable: result[dest].append(str(Path(executable).parent))
                                    except OSError: pass
                        except OSError: pass
            except OSError: pass
    return result

def first_file(paths):
    return next((str(Path(p).resolve()) for p in paths if p and Path(p).is_file()), '')

def metadata_ok(path):
    p = Path(path) if path else None
    if not p or not p.is_dir(): return False
    for file in p.glob('*.json'):
        try: data = json.loads(file.read_text(encoding='utf-8-sig'))
        except (OSError, ValueError): continue
        if isinstance(data, dict) and data.get('modelType') == 1 and data.get('shortName'): return True
    return False

def weights_ok(path):
    p = Path(path) if path else None
    return bool(p and p.is_dir() and (any(p.glob('*.tz')) or any(p.glob('*.tz3')) or (p / 'models').is_dir()))

def discover(existing=None, root=None):
    existing = dict(existing or {})
    root = Path(root or Path(os.environ['LOCALAPPDATA']) / 'DaVinciTopazBatch')
    reg = registry_paths()
    program_data = Path(os.environ.get('PROGRAMDATA', r'C:\ProgramData'))
    program_files = Path(os.environ.get('ProgramFiles', r'C:\Program Files'))
    local = Path(os.environ['LOCALAPPDATA'])
    # Limit fallback search to known installation layouts; never crawl user media.
    fixed = fixed_drives()
    resolve_dirs = reg['resolve'] + [str(program_files / 'Blackmagic Design/DaVinci Resolve')]
    resolve_dirs += [str(d / 'Program Files/Blackmagic Design/DaVinci Resolve') for d in fixed]
    resolve_dirs += [str(d / name) for d in fixed for name in ('DaVinci', 'DaVinci Resolve', 'DaVinciResolve')]
    topaz_dirs = reg['topaz'] + [str(program_files / 'Topaz Labs LLC' / n) for n in ('Topaz Video', 'Topaz Video AI')]
    topaz_dirs += [str(d / 'Program Files/Topaz Labs LLC' / n) for d in fixed for n in ('Topaz Video', 'Topaz Video AI')]
    candidates = [existing.get('resolve_lib'), os.environ.get('RESOLVE_SCRIPT_LIB')] + resolve_dirs
    selected = next((p for p in candidates if resolve_components(p)[1]), '')
    existing = normalize_resolve(existing, selected)
    existing['topaz'] = first_file([existing.get('topaz')] + [str(Path(p) / 'ffmpeg.exe') for p in topaz_dirs])
    data_dirs = [str(program_data / 'Topaz Labs LLC' / n / 'models') for n in ('Topaz Video', 'Topaz Video AI')]
    metadata = [existing.get('metadata')] + data_dirs + reg['weights']
    existing['metadata'] = next((str(Path(p)) for p in metadata if metadata_ok(p)), '')
    weights = [existing.get('weights')] + reg['weights'] + data_dirs
    existing['weights'] = next((str(Path(p)) for p in weights if weights_ok(p)), '')
    generic = [existing.get('ffmpeg'), str(root / 'tools/ffmpeg/bin/ffmpeg.exe'), shutil.which('ffmpeg')]
    generic += [str(p) for p in (local / 'Microsoft/WinGet/Packages').glob('*FFmpeg*/**/bin/ffmpeg.exe')]
    generic += [str(Path(os.environ.get('USERPROFILE', local)) / 'scoop/apps/ffmpeg/current/bin/ffmpeg.exe'), str(program_data / 'chocolatey/bin/ffmpeg.exe')]
    # Topaz's customized build is not a substitute for the independent decoder.
    generic = [p for p in generic if p and os.path.normcase(os.path.abspath(p)) != os.path.normcase(existing['topaz'])]
    existing['ffmpeg'] = first_file(generic)
    existing['ffprobe'] = first_file([existing.get('ffprobe'), str(Path(existing['ffmpeg']).with_name('ffprobe.exe')) if existing['ffmpeg'] else '', shutil.which('ffprobe')])
    existing.setdefault('output', str(root / 'renders'))
    existing.setdefault('mark_color', 'Purple')
    return existing

def load_settings(root):
    path = Path(root) / 'settings.json'
    prior = json.loads(path.read_text(encoding='utf-8-sig')) if path.exists() else {}
    return discover(prior, root)

def configure_resolve(config):
    import sys
    module = config.get('resolve_modules', '')
    library = config.get('resolve_lib', '')
    if not module or not library:
        raise RuntimeError('未找到 DaVinci Resolve 脚本接口，请运行一键安装器重新检测安装位置。')
    # Fusion independently discovers Python through its home variables/registry.
    # Pin it to this interpreter, including the unregistered embeddable runtime.
    runtime = Path(sys.base_prefix)
    if not (runtime / f'python{sys.version_info.major}{sys.version_info.minor}.dll').is_file():
        runtime = Path(sys.executable).resolve().parent
    os.environ['PYTHONHOME'] = str(runtime)
    os.environ['PYTHON3HOME'] = str(runtime)
    sys.path.insert(0, module)
    os.environ['RESOLVE_SCRIPT_LIB'] = library
    os.environ['RESOLVE_SCRIPT_API'] = str(Path(module).parent)
