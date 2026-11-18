"""Build the Windows offline installer from source and separately supplied vendor assets."""
from pathlib import Path
import hashlib
import json
import os
import subprocess
import zipfile

ROOT = Path(__file__).resolve().parent
VERSION = '2.5.2'
FILES = ['topaz_batch.py', 'topaz_environment.py', 'launcher.py', 'resolve_probe.py',
         'installer_core.py', '使用说明.md', '安装说明.md']
runtime = ROOT / 'vendor/runtime'
ffmpeg = ROOT / 'vendor/ffmpeg-9.0.2-essentials_build.zip'
if not (runtime / 'python.exe').is_file() or not (runtime / 'pythonw.exe').is_file():
    raise SystemExit('Put the Windows x64 Python runtime in vendor/runtime first.')
if not ffmpeg.is_file() or hashlib.sha256(ffmpeg.read_bytes()).hexdigest() != '60f467265b1e312373dbcd92200c2618a74850f98d3d078e94296bb3fa2047ba':
    raise SystemExit('Missing or incorrect vendor FFmpeg archive.')
compiler = Path(os.environ['WINDIR']) / 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
build = ROOT / 'build'; build.mkdir(exist_ok=True)
dist = ROOT / 'dist'; dist.mkdir(exist_ok=True)
entries = {name: ROOT / name for name in FILES}
entries.update({'runtime/' + p.relative_to(runtime).as_posix(): p for p in runtime.rglob('*')
                if p.is_file() and '__pycache__' not in p.parts})
entries['bundled/' + ffmpeg.name] = ffmpeg
manifest = {name: hashlib.sha256(path.read_bytes()).hexdigest() for name, path in entries.items()}
archive = build / 'Payload.zip'
with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as z:
    for name, path in entries.items():
        z.write(path, name, compress_type=zipfile.ZIP_STORED if name.startswith('bundled/') else zipfile.ZIP_DEFLATED)
    z.writestr('payload_manifest.json', json.dumps(manifest, indent=2))
output = dist / f'TopazBatch_Setup_v{VERSION}_Offline.exe'
subprocess.run([str(compiler), '/nologo', '/target:winexe', '/platform:x64', '/optimize+',
                '/out:' + str(output), '/resource:' + str(archive) + ',Payload.zip',
                '/r:System.Windows.Forms.dll', '/r:System.Drawing.dll', '/r:System.Web.Extensions.dll',
                '/r:System.IO.Compression.dll', '/r:System.IO.Compression.FileSystem.dll', str(ROOT/'Installer.cs')], check=True)
print(output)
print('SHA256:', hashlib.sha256(output.read_bytes()).hexdigest())
