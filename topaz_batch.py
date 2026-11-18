"""Resolve UIManager panel and local Topaz queue. Python standard library only."""
from pathlib import Path
import json
import hashlib
import copy
import msvcrt
import os
import queue
import re
import subprocess
import sys
import threading
import time
import traceback
import uuid
from fractions import Fraction
import xml.etree.ElementTree as ET
from urllib.parse import unquote, urlparse

ROOT = Path(__file__).resolve().parent
from topaz_environment import configure_resolve, load_settings
BOOT_CONFIG = load_settings(ROOT)
configure_resolve(BOOT_CONFIG)
import DaVinciResolveScript as bmd

WINDOW_ID = 'LocalTopazBatchPanel'
HIDDEN = subprocess.CREATE_NO_WINDOW


def save_json(path, data):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(path)


def probe(config, path):
    result = subprocess.run([config['ffprobe'], '-v', 'error', '-select_streams', 'v:0',
                             '-show_streams', '-of', 'json', str(path)],
                            capture_output=True, text=True, creationflags=HIDDEN, check=True)
    return json.loads(result.stdout)['streams'][0]


MODEL_NAMES = {'nyx': '尼克斯 Nyx', 'prob': '普罗透斯 Proteus', 'iris': '虹膜 Iris',
               'apo': '阿波罗 Apollo', 'thf': '忒伊亚 Theia · Fine Tune Fidelity'}
PARAMETER_LABELS = {'preBlur': '抗锯齿 / 去模糊', 'noise': '降噪', 'details': '改善细节',
                    'halo': '去光晕', 'blur': '锐化', 'compression': '压缩修复'}
MARK_COLORS = [('紫色', 'Purple'), ('橙色', 'Orange'), ('黄色', 'Yellow'),
               ('蓝色', 'Blue'), ('绿色', 'Green'), ('粉色', 'Pink')]


def resolution_dimensions(value):
    match = re.search(r'(\d+)\s*[xX×]\s*(\d+)', str(value or ''))
    if not match:
        return None
    dimensions = tuple(map(int, match.groups()))
    return dimensions if min(dimensions) > 0 else None


def find_low_resolution(timeline):
    """Read original media dimensions, independently of timeline sizing and filters."""
    matches, unknown, total, cache = [], [], 0, {}
    for track in range(1, timeline.GetTrackCount('video') + 1):
        for clip in timeline.GetItemListInTrack('video', track) or []:
            total += 1
            media = clip.GetMediaPoolItem()
            size = None
            if media:
                key = media.GetUniqueId()
                if key not in cache:
                    cache[key] = resolution_dimensions(media.GetClipProperty('Resolution'))
                size = cache[key]
            record = {'clip_id': clip.GetUniqueId(), 'name': clip.GetName(), 'track': track,
                      'resolution': size, 'before': clip.GetClipColor() or ''}
            if size is None:
                unknown.append(record)
            elif min(size) < 1080:
                matches.append((clip, record))
    return matches, unknown, total


def installed_models(config, model_type=1):
    weights = Path(config['weights'])
    files = [p.name for p in weights.glob('*') if p.suffix in ('.tz', '.tz3') and p.stat().st_size > 0]
    models = []
    for path in Path(config['metadata']).glob('*.json'):
        try:
            data = json.loads(path.read_text(encoding='utf-8-sig'))
        except (ValueError, OSError):
            continue
        if not isinstance(data, dict) or data.get('modelType') != model_type or not data.get('enabled'):
            continue
        prefix = f"{data.get('shortName')}-v{data.get('version')}-"
        cached = [name for name in files if name.startswith(prefix)]
        if cached:
            models.append({'id': path.stem, 'name': MODEL_NAMES.get(data.get('shortName'), data.get('displayName', path.stem)),
                           'cached': len(cached), 'auto': bool(data.get('autoModel')), 'backend': 'ffmpeg',
                           'parameters': data.get('parameters') or []})
    neural = weights / 'models' / 'slp26'
    runner = Path(config['topaz']).parent / 'neuroserver' / 'neuroserver.exe'
    if model_type == 1 and runner.is_file() and neural.is_dir() and any(neural.glob('blob.*')):
        models.append({'id': 'slp-2.6', 'name': '星光精确 2.6 · Starlight Precise',
                       'cached': len(list(neural.glob('blob.*'))), 'auto': False, 'backend': 'neuroserver'})
    return sorted(models, key=lambda item: (item['id'] != 'prob-4', item['name'], item['id']))


def size_label(job):
    if job.get('target_width') and job.get('target_height'):
        return f'{job["target_width"]}×{job["target_height"]}'
    return f'{job["scale"]}×'


def fitted_dimensions(source_info, job):
    """Fit display aspect into the requested canvas, using even pixel dimensions."""
    width, height = output_dimensions(source_info, job)
    sar = source_info.get('sample_aspect_ratio', '1:1')
    try:
        num, den = map(int, sar.split(':'))
        aspect = source_info['width'] * num / den / source_info['height']
        if aspect <= 0:
            raise ValueError('invalid SAR')
    except (ValueError, ZeroDivisionError, AttributeError):
        aspect = source_info['width'] / source_info['height']
    if width / height > aspect:
        width = max(2, min(width, round(height * aspect / 2) * 2))
    else:
        height = max(2, min(height, round(width / aspect / 2) * 2))
    return width, height


def fixed_size_filter(source_info, job):
    width, height = output_dimensions(source_info, job)
    fitted_w, fitted_h = fitted_dimensions(source_info, job)
    return (f'scale={fitted_w}:{fitted_h}:flags=lanczos,setsar=1,'
            f'pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black')


def output_path(job, custom_directory, use_source, batch_id):
    source = Path(job['source'])
    directory = source.parent if use_source else Path(custom_directory).expanduser().resolve() / batch_id
    fps = job.get('output_fps', job['source_fps'])
    size = size_label(job).replace('×', 'x')
    return directory / f'{source.stem}_Topaz_{job["model"]}_{size}_{fps:g}fps_{job["id"][:8]}.mov'


def output_dimensions(source_info, job):
    if job.get('target_width') and job.get('target_height'):
        return int(job['target_width']), int(job['target_height'])
    width, height = source_info['width'] * job['scale'], source_info['height'] * job['scale']
    if job['backend'] == 'neuroserver':
        factor = min(1, 3840 / max(width, height), 2160 / min(width, height))
        width, height = round(width * factor / 2) * 2, round(height * factor / 2) * 2
    return width, height


def source_signature(path):
    stat = Path(path).stat()
    return [stat.st_size, stat.st_mtime_ns]


def render_key(job):
    """One render per file, source range and identical processing settings."""
    data = {key: job.get(key) for key in ('source_signature', 'model', 'backend', 'scale',
            'source_fps', 'output_fps', 'process_frames', 'auto', 'parameters', 'interpolation', 'whole_source')}
    data['source'] = os.path.normcase(os.path.realpath(job['source']))
    if job.get('target_width') and job.get('target_height'):
        data['target_size'] = [job['target_width'], job['target_height']]
    if not job['whole_source']:
        data['range'] = [job['source_start'], job['source_end']]
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode('utf-8')).hexdigest()


def group_jobs(jobs):
    groups = {}
    for job in jobs:
        groups.setdefault(job.get('render_key', job['id']), []).append(job)
    return list(groups.values())


def mapping_warning(job):
    normal_frames = round(job['duration'] * job['source_fps'] / job['fps'])
    retimed = job.get('has_time_remap', False) or abs(normal_frames - (job['source_end'] - job['source_start'])) > 1
    if retimed and not job['whole_source']:
        return '原片段已变速：片段范围模式只生成文件；请选择整源模式自动映射回填。'
    if retimed:
        return '变速片段将保留时间映射回填，完成后需人工检查画面、入出点及变速衔接。'
    return ''


REVIEW_NOTICE = '需人工检查：已保留变速／帧率映射，请检查画面、入出点及变速衔接。'


def prepare_conform_document(document, job, info):
    """FCP7 time-remap curves use timeline frames, not native media frames."""
    clip = document.find('./sequence/media/video/track/clipitem')
    file = clip.find('file')
    # Distinct identities prevent XML imports from binding to the original media.
    clip.set('id', 'topaz-clip-' + job['id'])
    file.set('id', 'topaz-file-' + job['id'])
    file.find('pathurl').text = Path(job['output']).as_uri()
    file.find('name').text = Path(job['output']).name
    for tag in ('width', 'height'):
        for node in file.findall('.//' + tag):
            node.text = str(info[tag])
    if job['output_fps'] != job['source_fps']:
        effect = clip.find("filter/effect[effectid='timeremap']")
        if effect is not None and effect.find("parameter[parameterid='graphdict']") is None:
            raise RuntimeError('达芬奇未导出完整变速曲线（部分倒放／定格片段），无法安全自动回填；高清文件已保留，请人工对齐。')
        fps = float(Fraction(info['r_frame_rate']))
        if abs(fps - job['output_fps']) > .01:
            raise RuntimeError('高清文件实际帧率与队列不符，已停止映射回填。')
        nominal = round(fps)
        ntsc = abs(fps - nominal * 1000 / 1001) < .002
        for rate in file.findall('.//rate'):
            rate.find('timebase').text = str(nominal)
            rate.find('ntsc').text = 'TRUE' if ntsc else 'FALSE'
        for duration in file.findall('.//duration'):
            duration.text = str(int(info['nb_frames']))


def conform_matches(clip, job):
    if int(clip.GetDuration()) != job['duration']:
        return False
    media = clip.GetMediaPoolItem()
    if (os.path.normcase(os.path.normpath(media.GetClipProperty('File Path'))) !=
            os.path.normcase(os.path.normpath(job['output']))):
        return False
    if abs(float(media.GetClipProperty('FPS')) - job['output_fps']) > .01:
        return False
    first, last = int(clip.GetSourceStartFrame()), int(clip.GetSourceEndFrame())
    if job['output_fps'] == job['source_fps']:
        return first == job['source_start'] and abs(last - job['source_end_raw']) <= 1
    # SDK endpoints are integer samples. Compare in source-time units, allowing
    # one original sample for rounding; the XML retains the entire original curve.
    ratio = job['output_fps'] / job['source_fps']
    return (abs(first / ratio - job['source_start']) <= 1 + 1e-6
            and abs(last / ratio - job['source_end_raw']) <= 1 + 1e-6)


def conform_curve_matches(expected, actual, job):
    """Reject a lost/changed curve even when its two endpoints happen to match."""
    selector = "./sequence/media/video/track/clipitem"
    before, after = expected.find(selector), actual.find(selector)
    if before is None or after is None:
        return False
    for tag in ('in', 'out'):
        if before.findtext(tag) != after.findtext(tag):
            return False
    graph = "filter/effect[effectid='timeremap']/parameter[parameterid='graphdict']"
    left, right = before.find(graph), after.find(graph)
    if left is None:
        return right is None
    if right is None:
        return False
    a = [(float(k.findtext('when')), float(k.findtext('value'))) for k in left.findall('keyframe')]
    b = [(float(k.findtext('when')), float(k.findtext('value'))) for k in right.findall('keyframe')]
    # FCP7 round trips quantize the graph by a media sample. Do not accept a
    # changed knot layout or larger time drift; leave the output for inspection.
    tolerance = job['fps'] / min(job['source_fps'], job['output_fps']) + 1e-6
    return bool(a) and len(a) == len(b) and all(
        abs(x[0] - y[0]) < .001 and abs(x[1] - y[1]) <= tolerance for x, y in zip(a, b))


def source_start_matches(candidate, job, first_frame):
    # Resolve's integer source-frame getter truncates mixed-rate positions.
    # The subframe left offset preserves their actual timeline-frame time.
    expected = job.get('source_left_offset') if job['whole_source'] else 0.0
    actual = candidate.GetLeftOffset(True) if expected is not None else None
    if expected is not None and actual is not None:
        tolerance = job['fps'] / job['output_fps'] / 2 + 1e-6
        return abs(float(actual) - expected) <= tolerance
    return int(candidate.GetSourceStartFrame()) == first_frame


class Panel:
    def __init__(self, resolve):
        self.resolve = resolve
        self.config = dict(BOOT_CONFIG)
        self.ui = resolve.Fusion().UIManager
        self.dispatcher = bmd.UIDispatcher(self.ui)
        self.messages = queue.Queue()
        self.stop = threading.Event()
        self.running = False
        self.closing = False
        self.close_requested = False
        self.jobs = []
        self.rows = []
        self.state_path = ROOT / 'last_queue.json'
        self.color_undo_path = ROOT / 'last_color_scan.json'
        self.project = None
        self.timeline = None
        self.batch_id = ''
        self.queue_project_id = None
        self.queue_timeline_id = None
        self.models = []
        self.render_groups = {}
        ui = self.ui
        parameter_rows = []
        for index in range(3):
            cells = []
            for slot in (index * 2, index * 2 + 1):
                cells.extend([ui.Label({'ID': f'ParamLabel{slot}', 'Text': '', 'Weight': 1}),
                              ui.SpinBox({'ID': f'Param{slot}', 'Minimum': -100, 'Maximum': 100, 'Value': 0, 'Weight': 0.35})])
            parameter_rows.append(ui.HGroup({'Weight': 0}, cells))
        self.win = self.dispatcher.AddWindow(
            {'ID': WINDOW_ID, 'WindowTitle': 'Topaz 批量高清 · v2.5.2',
             'Geometry': [120, 50, 1100, 810], 'MinimumSize': [960, 720], 'Events': {'Resize': True, 'Close': True}},
            ui.VGroup({'Spacing': 8}, [
                ui.HGroup({'ID': 'ContextRow', 'Weight': 0}, [
                    ui.Label({'ID': 'Context', 'Text': '读取当前时间线…'}),
                    ui.Button({'ID': 'Refresh', 'Text': '刷新时间线 / 模型', 'Weight': 0}),
                ]),
                ui.VGroup({'ID': 'SettingsSection', 'Weight': 0, 'Spacing': 6}, [
                    ui.Label({'Text': '<b>1　设置高清参数</b>', 'Weight': 0}),
                    ui.HGroup({'Weight': 0}, [
                        ui.Label({'Text': '本机模型', 'Weight': 0}),
                        ui.ComboBox({'ID': 'Model', 'Weight': 1.7, 'Events': {'CurrentIndexChanged': True}}),
                        ui.Label({'Text': '输出尺寸', 'Weight': 0}), ui.ComboBox({'ID': 'Scale', 'Weight': 0.7}),
                        ui.Label({'Text': '输出帧率', 'Weight': 0}),
                        ui.ComboBox({'ID': 'FPS', 'Weight': 0.7, 'Events': {'CurrentIndexChanged': True}}),
                    ]),
                    ui.HGroup({'Weight': 0}, [
                        ui.Label({'Text': '高清范围', 'Weight': 0}), ui.ComboBox({'ID': 'Scope'}),
                        ui.CheckBox({'ID': 'Auto', 'Text': '自动参数', 'Checked': True, 'Weight': 0, 'Events': {'Toggled': True}}),
                        ui.CheckBox({'ID': 'Advanced', 'Text': '高级参数', 'Weight': 0, 'Events': {'Toggled': True}}),
                        ui.CheckBox({'ID': 'MoreSettings', 'Text': '输出与模型说明', 'Weight': 0, 'Events': {'Toggled': True}}),
                    ]),
                    ui.VGroup({'ID': 'ParameterGroup', 'Hidden': True, 'Weight': 0}, parameter_rows + [
                        ui.HGroup({'Weight': 0}, [ui.Label({'Text': '恢复原始细节'}),
                            ui.SpinBox({'ID': 'Blend', 'Minimum': 0, 'Maximum': 100, 'Value': 38, 'Suffix': '%', 'Weight': 0.35}),
                            ui.Label({'Text': '自动模式下，以上六项由 Topaz 估计。', 'Weight': 1.35})])]),
                    ui.HGroup({'ID': 'InterpolationGroup', 'Hidden': True, 'Weight': 0}, [
                        ui.Label({'Text': '补帧模型', 'Weight': 0}), ui.ComboBox({'ID': 'Interpolation', 'Enabled': False}),
                        ui.Label({'Text': '整源支持变速＋补帧回填；映射完成后需人工检查。', 'Weight': 1.3}),
                    ]),
                    ui.Label({'ID': 'ModelInfo', 'Text': '', 'Hidden': True, 'WordWrap': True, 'Weight': 0}),
                    ui.VGroup({'ID': 'MoreSettingsGroup', 'Hidden': True, 'Weight': 0}, [
                        ui.CheckBox({'ID': 'SourceOutput', 'Text': '输出到各自原视频所在文件夹', 'Checked': True, 'Weight': 0, 'Events': {'Toggled': True}}),
                        ui.HGroup({'ID': 'OutputGroup', 'Hidden': True, 'Weight': 0}, [
                            ui.Label({'Text': '输出目录', 'Weight': 0}),
                            ui.LineEdit({'ID': 'Output', 'Text': self.config['output'], 'Enabled': False}),
                            ui.Button({'ID': 'Browse', 'Text': '选择…', 'Weight': 0, 'Enabled': False}),
                        ]),
                    ]),
                    ui.Label({'ID': 'OutputSummary', 'Text': '', 'Weight': 0}),
                ]),
                ui.VGroup({'ID': 'SourceSection', 'Weight': 0, 'Spacing': 6}, [
                    ui.Label({'Text': '<b>2　筛选片段并加入队列</b>', 'Weight': 0}),
                    ui.HGroup({'Weight': 0}, [
                        ui.Label({'Text': '视频轨道', 'Weight': 0}), ui.ComboBox({'ID': 'Track'}),
                        ui.Label({'Text': '片段颜色', 'Weight': 0}), ui.ComboBox({'ID': 'Color'}),
                        ui.Button({'ID': 'Scan', 'Text': '扫描筛选 → 新队列', 'Weight': 0, 'MinimumSize': [170, 28]}),
                    ]),
                    ui.HGroup({'Weight': 0}, [
                        ui.Label({'Text': '全时间线低清检测', 'Weight': 0}),
                        ui.Button({'ID': 'QueueLow', 'Text': '检测低于 1080P → 追加队列', 'Weight': 1.4}),
                        ui.Button({'ID': 'MarkLow', 'Text': '低于 1080P 统一标色', 'Weight': 0.8}),
                    ]),
                    ui.HGroup({'Weight': 0}, [
                        ui.Label({'Text': '720P–<1080P', 'Weight': 0}),
                        ui.ComboBox({'ID': 'MarkColor', 'Weight': 0.6}),
                        ui.Label({'Text': '低于 720P', 'Weight': 0}),
                        ui.ComboBox({'ID': 'Mark720Color', 'Weight': 0.6}),
                        ui.Button({'ID': 'MarkBands', 'Text': '按分辨率分档标色', 'Weight': 1}),
                    ]),
                    ui.Label({'Text': '入队保存当前参数；修改参数后需重新扫描。同源、同参数自动合并为一次高清。',
                              'Weight': 0, 'WordWrap': True}),
                ]),
                ui.HGroup({'ID': 'QueueHeader', 'Weight': 0}, [
                    ui.Label({'Text': '<b>3　检查队列并开始处理</b>', 'Weight': 0}),
                    ui.Label({'ID': 'QueueTarget', 'Text': '尚未建立队列'}),
                    ui.CheckBox({'ID': 'ShowDetails', 'Text': '片段详情', 'Weight': 0, 'Events': {'Toggled': True}}),
                    ui.CheckBox({'ID': 'MoreTools', 'Text': '更多操作', 'Weight': 0, 'Events': {'Toggled': True}}),
                ]),
                ui.Label({'ID': 'QueueSummary', 'Text': '队列为空，请先扫描片段。', 'Weight': 0, 'WordWrap': True}),
                ui.Tree({'ID': 'Queue', 'ColumnCount': 6, 'RootIsDecorated': False, 'MinimumSize': [0, 120],
                         'AlternatingRowColors': False, 'SelectionMode': 'ExtendedSelection', 'UniformRowHeights': True,
                         'Events': {'ItemSelectionChanged': True}}),
                ui.TextEdit({'ID': 'Details', 'ReadOnly': True, 'AcceptRichText': False,
                             'Hidden': True, 'Weight': 0, 'MinimumSize': [0, 76], 'MaximumSize': [16777215, 96]}),
                ui.HGroup({'ID': 'ToolsGroup', 'Hidden': True, 'Weight': 0}, [
                    ui.Button({'ID': 'Remove', 'Text': '移出选中项', 'Enabled': False}),
                    ui.Button({'ID': 'Folder', 'Text': '打开输出目录', 'Enabled': False}),
                    ui.Button({'ID': 'Log', 'Text': '查看处理日志', 'Enabled': False}),
                    ui.Button({'ID': 'Retry', 'Text': '重试失败 / 待回填', 'Enabled': False}),
                    ui.Button({'ID': 'UndoColor', 'Text': '撤销上次标色'}),
                    ui.Button({'ID': 'ClosePanel', 'Text': '关闭面板'}),
                ]),
                ui.Label({'ID': 'Progress', 'Text': '', 'Weight': 0, 'MinimumSize': [0, 34]}),
                ui.HGroup({'ID': 'ActionBar', 'Weight': 0}, [
                    ui.Button({'ID': 'Start', 'Text': '开始全部等待项', 'MinimumSize': [220, 36]}),
                    ui.Button({'ID': 'StartSelected', 'Text': '处理选中片段', 'Enabled': False, 'MinimumSize': [210, 36]}),
                    ui.Button({'ID': 'Stop', 'Text': '当前源文件完成后停止', 'Enabled': False, 'MinimumSize': [230, 36]}),
                ]),
                ui.Label({'ID': 'Status', 'Text': '先设置参数，再筛选入队。', 'WordWrap': True, 'Weight': 0}),
                ui.Button({'ID': 'Tick', 'Text': '', 'Hidden': True}),
            ]))
        self.items = self.win.GetItems()
        self.items['Start'].StyleSheet = ('QPushButton {background:#246ba2; color:white; font-weight:bold; border:1px solid #478bc0; border-radius:4px;}'
            'QPushButton:hover {background:#2f7db7;} QPushButton:disabled {background:#34383c; color:#858b90; border-color:#474c50;}')
        self.items['StartSelected'].StyleSheet = ('QPushButton {border:1px solid #568bb2; border-radius:4px; font-weight:bold;}'
            'QPushButton:disabled {color:#858b90; border-color:#474c50;}')
        self.items['Queue'].StyleSheet = 'QTreeView::item {padding:3px 4px;} QTreeView {selection-background-color:#385b79; selection-color:white;}'
        self.items['OutputSummary'].StyleSheet = 'color:#b4bec5;'
        self.items['QueueTarget'].StyleSheet = 'color:#b4bec5;'
        for key, hint in {
            'Scan': '把当前筛选与参数保存为新队列。修改参数后请重新扫描。',
            'Auto': '勾选后由 Topaz 自动估计六项增强参数。取消勾选可手动调节。',
            'Advanced': '展开或收起参数。处理期间也可收起，参数值在处理中锁定。',
            'FPS': '改变输出文件帧率，不改变片段播放时长和时间线帧率。',
            'SourceOutput': '每个输出文件保存到对应源文件旁，使用新文件名。',
            'Stop': '当前源文件及它的全部回填位置完成后停止，点击开始队列可继续。',
            'Retry': '失败项重新处理，已生成的文件只重试回填。',
            'MarkLow': '用第一档选定的颜色统一标记全部源素材短边 <1080 的片段（包含 <720）。包含禁用片段，不受上方筛选影响。',
            'MarkColor': '720P–<1080P 档的颜色，也用于“低于 1080P 统一标色”。默认紫色。',
            'MarkBands': '按源视频短边分档：<720 使用第二种颜色，720–<1080 使用第一种颜色；1080 及以上不改色。支持撤销。',
            'Mark720Color': '低于 720P 的颜色，默认橙色；分档标色时须与另一档不同。',
            'QueueLow': '重新检测并标色，把本次低清片段追加到队列。排除已在队列中的片段，禁用片段不入队；使用当前模型和倍率。',
            'UndoColor': '恢复上次标色前的片段颜色；之后被手动改色的片段会跳过。',
        }.items():
            self.items[key].ToolTip = hint
        self.items['Queue'].SetHeaderLabels(['片段', '轨道 / 颜色', '范围 / 帧数', '模型 / 输出', '进度', '状态'])
        for i, width in enumerate([230, 105, 150, 170, 65, 300]):
            self.items['Queue'].ColumnWidth[i] = width
        for value in ['1×', '2×', '4×', '4K UHD · 3840×2160']:
            self.items['Scale'].AddItem(value)
        self.items['Scale'].CurrentIndex = 3
        self.items['Scale'].ToolTip = '固定 4K 保持画面比例，补黑边到 3840×2160；也可选择源分辨率的 1× / 2× / 4×。'
        self.items['Scope'].AddItems(['整个源文件（默认）', '仅时间线片段'])
        self.fps_options = [None, 25, 30, 50, 60]
        self.items['FPS'].AddItems(['保持源帧率', '25 fps', '30 fps', '50 fps', '60 fps'])
        self.items['FPS'].CurrentIndex = 4
        self.items['MarkColor'].AddItems([f'{label} {name}' for label, name in MARK_COLORS])
        self.items['MarkColor'].CurrentIndex = next((i for i, (_, name) in enumerate(MARK_COLORS)
                                                    if name == self.config.get('mark_color', 'Purple')), 0)
        self.items['Mark720Color'].AddItems([f'{label} {name}' for label, name in MARK_COLORS])
        self.items['Mark720Color'].CurrentIndex = next((i for i, (_, name) in enumerate(MARK_COLORS)
                                                       if name == self.config.get('mark_720_color', 'Orange')), 1)
        self.items['QueueLow'].ToolTip = '扫描全部源视频短边 <1080 的片段，包含 <720 和 720–<1080 两档；保留现有颜色，不受轨道或颜色筛选影响。禁用片段不入队。'
        for name, method in [('Refresh', self.refresh), ('Scan', self.scan), ('Remove', self.remove),
                             ('Start', self.start), ('Retry', self.retry), ('Stop', self.request_stop), ('Browse', self.browse),
                             ('StartSelected', self.start_selected),
                             ('Folder', self.open_output), ('Log', self.open_log),
                             ('MarkLow', self.mark_low_resolution), ('QueueLow', self.queue_low_resolution),
                             ('MarkBands', self.mark_resolution_bands),
                             ('UndoColor', self.undo_color)]:
            self.win.On[name].Clicked = self.guard(method)
        self.win.On.ClosePanel.Clicked = self.guard(self.close)
        self.win.On[WINDOW_ID].Close = self.close
        self.win.On[WINDOW_ID].Resize = self.guard(self.fit_layout)
        self.win.On.Tick.Clicked = self.guard(self.drain)
        self.win.On.SourceOutput.Toggled = self.guard(self.set_controls)
        self.win.On.FPS.CurrentIndexChanged = self.guard(self.set_controls)
        self.win.On.Model.CurrentIndexChanged = self.guard(self.model_changed)
        self.win.On.Auto.Toggled = self.guard(self.set_controls)
        self.win.On.Advanced.Toggled = self.guard(self.set_controls)
        self.win.On.MoreSettings.Toggled = self.guard(self.set_controls)
        self.win.On.MoreTools.Toggled = self.guard(self.toggle_tools)
        self.win.On.ShowDetails.Toggled = self.guard(self.show_details)
        self.win.On.Queue.ItemSelectionChanged = self.guard(self.show_details)
        self.refresh()
        self.guard(self.restore_queue)(None)
        self.update_rows()
        self.show_details()
        self.fit_layout()

    def guard(self, method):
        def handler(event):
            try:
                method(event)
            except Exception as exc:
                self.items['Status'].Text = str(exc)
                with (ROOT / 'panel_errors.log').open('a', encoding='utf-8') as log:
                    log.write(traceback.format_exc() + '\n')
        return handler

    def refresh(self, event=None):
        if self.running:
            return
        project = self.resolve.GetProjectManager().GetCurrentProject()
        timeline = project.GetCurrentTimeline() if project else None
        if not timeline:
            raise RuntimeError('请先打开项目和时间线。')
        self.items['Context'].Text = f'{project.GetName()}  /  {timeline.GetName()}'
        self.items['Track'].Clear()
        self.items['Track'].AddItem('全部视频轨道')
        colors = set()
        for index in range(1, timeline.GetTrackCount('video') + 1):
            self.items['Track'].AddItem(f'V{index} · {timeline.GetTrackName("video", index)}')
            colors.update(item.GetClipColor() or '无颜色' for item in timeline.GetItemListInTrack('video', index))
        if timeline.GetTrackCount('video'):
            self.items['Track'].CurrentIndex = 1
        self.items['Color'].Clear()
        self.items['Color'].AddItems(['全部颜色'] + sorted(colors))
        self.models = installed_models(self.config)
        self.items['Model'].Clear()
        self.items['Model'].AddItems([f'{model["name"]} · {model["id"]}' for model in self.models])
        self.items['Model'].CurrentIndex = next((i for i, model in enumerate(self.models)
                                                if model['id'].startswith('prob-')), 0)
        self.interpolation_models = installed_models(self.config, 2)
        self.items['Interpolation'].Clear()
        self.items['Interpolation'].AddItems([model['name'] for model in self.interpolation_models])
        if not self.models:
            raise RuntimeError('模型目录中未找到已下载的增强模型，请检查 settings.json 中的 weights 路径。')
        self.model_changed()
        self.items['Status'].Text = f'已刷新当前时间线和本机模型：{len(self.models)} 个增强模型、{len(self.interpolation_models)} 个补帧模型；现有队列保留。'
        if not any(model['id'].startswith('prob-') for model in self.models):
            self.items['Status'].Text += ' 本机未下载 Proteus，已选其他可用模型，请检查后入队。'
        if not self.interpolation_models:
            self.items['Status'].Text += ' 未下载补帧模型；60 fps 需先下载 Apollo 等补帧模型，或改为保持源帧率。'

    def model_changed(self, event=None):
        index = int(self.items['Model'].CurrentIndex)
        if not 0 <= index < len(self.models):
            return
        model = self.models[index]
        for slot in range(6):
            parameters = model.get('parameters', [])
            parameter = parameters[slot] if slot < len(parameters) else None
            self.items[f'Param{slot}'].Hidden = parameter is None
            self.items[f'ParamLabel{slot}'].Hidden = parameter is None
            if parameter:
                label = PARAMETER_LABELS.get(parameter['name'], parameter.get('guiName', parameter['name']))
                if parameter.get('guiName') == 'Reduce Large Grain':
                    label = '减少大颗粒'
                self.items[f'ParamLabel{slot}'].Text = label
                self.items[f'Param{slot}'].SetRange(round(parameter['min'] * 100), round(parameter['max'] * 100))
                self.items[f'Param{slot}'].Value = round(parameter['default'] * 100)
        self.items['Blend'].Value = 38 if model['id'] == 'nyx-3' else 20
        self.items['ModelInfo'].Text = ('星光 2.6 使用本机 Neuroserver，柔和度 1；输出最高 4K，超出时等比限制。'
                                       if model['backend'] == 'neuroserver' else '参数范围读取自本机 Topaz 模型定义。')
        self.set_controls()

    def browse(self, event=None):
        path = self.resolve.Fusion().RequestDir(self.items['Output'].Text)
        if path:
            self.items['Output'].Text = path

    def mark_resolution_bands(self, event=None):
        return self.mark_low_resolution(event, banded=True)

    def mark_low_resolution(self, event=None, banded=False):
        if self.running:
            return set()
        project = self.resolve.GetProjectManager().GetCurrentProject()
        timeline = project.GetCurrentTimeline() if project else None
        if not timeline:
            raise RuntimeError('请先打开项目和时间线。')
        color = MARK_COLORS[int(self.items['MarkColor'].CurrentIndex)][1]
        lower_color = MARK_COLORS[int(self.items['Mark720Color'].CurrentIndex)][1]
        if banded and color == lower_color:
            raise RuntimeError('分档标色需要两种不同颜色，请修改其中一档的颜色。')
        matches, unknown, total = find_low_resolution(timeline)
        classified = [(clip, dict(record, after=lower_color if banded and min(record['resolution']) < 720 else color))
                      for clip, record in matches]
        changed = [(clip, record) for clip, record in classified if record['before'] != record['after']]
        if changed:
            # Record original colors before the first mutation, for recovery too.
            save_json(self.color_undo_path, {'project_id': project.GetUniqueId(),
                      'timeline_id': timeline.GetUniqueId(), 'changes': [record for _, record in changed]})
        failed = []
        for clip, record in changed:
            if not clip.SetClipColor(record['after']):
                failed.append(record)
        if changed:
            self.resolve.GetProjectManager().SaveProject()
        self.config['mark_color'] = color
        self.config['mark_720_color'] = lower_color
        save_json(ROOT / 'settings.json', self.config)
        save_json(ROOT / 'resolution_scan.json', {'timeline': timeline.GetName(), 'total': total,
                  'mode': 'bands' if banded else 'uniform',
                  'matches': [record for _, record in classified], 'unknown': unknown, 'failed': failed})
        self.refresh_color_choices(timeline)
        self.set_controls()
        self.items['Context'].Text = f'{project.GetName()}  /  {timeline.GetName()}'
        self.items['Status'].Text = (f'已检查全部 {total} 个视频片段，低于 1080P 共 {len(matches)} 个，'
                                     f'已标为 {color} {len(matches) - len(failed)} 个；'
                                     f'分辨率未知 {len(unknown)} 个，标色失败 {len(failed)} 个。')
        if banded:
            low_count = sum(min(record['resolution']) < 720 for _, record in matches)
            self.items['Status'].Text = (f'已分档检查 {total} 个片段：<720P {low_count} 个 → {lower_color}；'
                                         f'720P–<1080P {len(matches)-low_count} 个 → {color}。'
                                         f'分辨率未知 {len(unknown)} 个，标色失败 {len(failed)} 个。'
                                         '“检测低于 1080P → 追加队列”仍包含以上两档。')
        return {record['clip_id'] for _, record in matches}

    def refresh_color_choices(self, timeline):
        # Preserve enhancement parameters when coloring or undoing colors.
        previous_color = self.items['Color'].CurrentText
        colors = sorted({clip.GetClipColor() or '无颜色' for track in range(1, timeline.GetTrackCount('video') + 1)
                         for clip in timeline.GetItemListInTrack('video', track) or []})
        self.items['Color'].Clear()
        self.items['Color'].AddItems(['全部颜色'] + colors)
        self.items['Color'].CurrentIndex = (colors.index(previous_color) + 1) if previous_color in colors else 0

    def queue_low_resolution(self, event=None):
        if self.running:
            return
        # Refuse mixed-timeline queues before changing any colors.
        project = self.resolve.GetProjectManager().GetCurrentProject()
        timeline = project.GetCurrentTimeline() if project else None
        if not timeline:
            raise RuntimeError('请先打开项目和时间线。')
        same_queue = (self.project and self.timeline and self.project.GetUniqueId() == project.GetUniqueId()
                      and self.timeline.GetUniqueId() == timeline.GetUniqueId())
        if self.jobs and not same_queue and any(j['status'] not in ('已回填', '跳过') for j in self.jobs):
            raise RuntimeError('现有未完成队列属于另一时间线，请先完成它或移出队列。')
        matches, unknown, total = find_low_resolution(timeline)
        ids = {record['clip_id'] for _, record in matches}
        summary = (f'已检查全部 {total} 个视频片段，低于 1080P 共 {len(matches)} 个（含低于 720P）；'
                   f'分辨率未知 {len(unknown)} 个。保留现有颜色。')
        added = self.scan(clip_ids=ids, append=bool(same_queue)) if ids else 0
        self.items['Status'].Text = (f'{summary} 新加入 {added} 项；已在队列或禁用的片段不重复加入。'
                                     '检查后点击“开始全部等待项”。')

    def undo_color(self, event=None):
        if self.running:
            return
        state = json.loads(self.color_undo_path.read_text(encoding='utf-8'))
        project = self.resolve.GetProjectManager().GetCurrentProject()
        timeline = project.GetCurrentTimeline() if project else None
        if (not timeline or project.GetUniqueId() != state['project_id']
                or timeline.GetUniqueId() != state['timeline_id']):
            raise RuntimeError('请切回上次标色的项目和时间线，再撤销标色。')
        clips = {clip.GetUniqueId(): clip for track in range(1, timeline.GetTrackCount('video') + 1)
                 for clip in timeline.GetItemListInTrack('video', track) or []}
        restored, skipped, failed = 0, 0, []
        for record in state['changes']:
            clip = clips.get(record['clip_id'])
            if not clip or clip.GetClipColor() != record['after']:
                skipped += 1
                continue
            success = clip.SetClipColor(record['before']) if record['before'] else clip.ClearClipColor()
            if success:
                restored += 1
            else:
                failed.append(record)
        if failed:
            state['changes'] = failed
            save_json(self.color_undo_path, state)
        else:
            self.color_undo_path.unlink(missing_ok=True)
        self.resolve.GetProjectManager().SaveProject()
        self.refresh_color_choices(timeline)
        self.set_controls()
        self.items['Status'].Text = f'已恢复 {restored} 个片段原颜色，跳过已另行改色／删除的 {skipped} 个，失败 {len(failed)} 个。'

    def scan(self, event=None, clip_ids=None, append=False):
        if self.running:
            return
        project = self.resolve.GetProjectManager().GetCurrentProject()
        timeline = project.GetCurrentTimeline()
        model = self.models[int(self.items['Model'].CurrentIndex)]
        size_index = int(self.items['Scale'].CurrentIndex)
        fixed_4k = size_index == 3
        scale = [1, 2, 4, 1][size_index]
        selected_track = int(self.items['Track'].CurrentIndex)
        selected_color = self.items['Color'].CurrentText
        whole_source = int(self.items['Scope'].CurrentIndex) == 0
        target_fps = self.fps_options[int(self.items['FPS'].CurrentIndex)]
        if target_fps and not self.interpolation_models:
            raise RuntimeError('未找到已下载的补帧模型，请先在 Topaz 下载补帧模型，再刷新。')
        interpolation = self.interpolation_models[int(self.items['Interpolation'].CurrentIndex)]['id'] if target_fps else ''
        parameters = {}
        if model['backend'] == 'ffmpeg':
            parameters['blend'] = float(self.items['Blend'].Value) / 100
            if not self.items['Auto'].Checked:
                for slot, parameter in enumerate(model.get('parameters', [])[:6]):
                    parameters[parameter['name'].lower()] = float(self.items[f'Param{slot}'].Value) / 100
        fps = float(timeline.GetSetting('timelineFrameRate'))
        jobs = []
        for track in range(1, timeline.GetTrackCount('video') + 1):
            if clip_ids is None and selected_track and track != selected_track:
                continue
            for clip in timeline.GetItemListInTrack('video', track):
                if clip_ids is not None and clip.GetUniqueId() not in clip_ids:
                    continue
                color = clip.GetClipColor() or '无颜色'
                if clip_ids is None and selected_color != '全部颜色' and color != selected_color:
                    continue
                if not clip.GetClipEnabled():
                    continue
                media = clip.GetMediaPoolItem()
                path = media.GetClipProperty('File Path') if media else ''
                source_fps = float(media.GetClipProperty('FPS') or fps) if media else fps
                raw_start, raw_end = clip.GetSourceStartFrame(), clip.GetSourceEndFrame()
                missing_bounds = raw_start is None or raw_end is None
                source_start = int(raw_start) if raw_start is not None else 0
                source_end_raw = int(raw_end) if raw_end is not None else -1
                source_end = source_end_raw + 1
                count = int(clip.GetDuration())
                normal_span = round(count * source_fps / fps)
                # Resolve may report the source end as inclusive at the file boundary.
                if abs(source_end_raw - source_start - normal_span) <= 1:
                    source_end = source_start + normal_span
                problem = ''
                if not path or not Path(path).is_file():
                    problem = '源文件不可用；仅支持有独立源视频路径的片段'
                if missing_bounds:
                    problem = '无源视频帧区间：文本、转场或生成器等项目不支持直接高清'
                total_frames = int(media.GetClipProperty('Frames') or 0) if media else 0
                process_frames = total_frames if whole_source else source_end - source_start
                if process_frames <= 0 and not problem:
                    problem = '无法读取源文件帧数'
                jobs.append({'id': uuid.uuid4().hex, 'clip_id': clip.GetUniqueId(), 'name': clip.GetName(),
                             'source': path, 'track': track, 'color': color, 'start': int(clip.GetStart()),
                             'duration': count, 'source_start': source_start, 'source_end': source_end,
                             'source_left_offset': clip.GetLeftOffset(True),
                             'source_end_raw': source_end_raw,
                             'fps': fps, 'source_fps': source_fps, 'model': model['id'], 'scale': scale,
                             'whole_source': whole_source, 'process_frames': process_frames,
                             'output_fps': target_fps or source_fps, 'interpolation': interpolation,
                             'output_frames': round(process_frames * (target_fps or source_fps) / source_fps),
                             'backend': model['backend'],
                             'parameters': parameters,
                             'auto': bool(self.items['Auto'].Checked and model['auto']),
                             'status': '跳过' if problem else '等待', 'detail': problem,
                             'progress': 0, 'output': '', 'returned_id': ''})
        existing = self.jobs if append else []
        existing_ids = {job['clip_id'] for job in existing}
        jobs = [job for job in jobs if job['clip_id'] not in existing_ids]
        for job in jobs:
            if fixed_4k:
                job.update(target_width=3840, target_height=2160)
            job['return_warning'] = mapping_warning(job)
            if Path(job['source']).is_file():
                job['source_signature'] = source_signature(job['source'])
            job['render_key'] = render_key(job)
        self.project, self.timeline = project, timeline
        self.queue_project_id = project.GetUniqueId()
        self.queue_timeline_id = timeline.GetUniqueId()
        self.items['Context'].Text = f'{project.GetName()}  /  {timeline.GetName()}'
        if not existing:
            self.batch_id = time.strftime('%Y%m%d_%H%M%S') + '_' + uuid.uuid4().hex[:4]
        self.jobs = sorted(existing + jobs, key=lambda job: (job['start'], job['track']))
        self.config['output'] = self.items['Output'].Text
        self.config['last_model'] = model['id']
        save_json(ROOT / 'settings.json', self.config)
        self.redraw()
        self.persist()
        ready = [job for job in self.jobs if job['status'] != '跳过']
        self.items['Status'].Text = (f'队列 {len(self.jobs)} 个片段，{len(ready)} 个可处理，{len(self.jobs)-len(ready)} 个跳过；'
                                     f'{len(group_jobs(ready))} 个独立源文件任务。相同源文件和参数只高清一次。')
        return len(jobs)

    def redraw(self):
        tree = self.items['Queue']
        tree.Clear()
        self.rows = []
        self.row_cache = {}
        self.selected_ids = set()
        for job in self.jobs:
            row = tree.NewItem()
            tree.AddTopLevelItem(row)
            self.rows.append(row)
        self.items['QueueTarget'].Text = ('回填目标：' + self.timeline.GetName() if self.timeline else '尚未建立队列')
        self.items['QueueTarget'].ToolTip = self.items['QueueTarget'].Text
        self.update_rows()
        self.show_details()

    def update_rows(self):
        if not hasattr(self, 'row_cache'):
            self.row_cache = {}
        groups = group_jobs(self.jobs)
        shared_counts = {job['id']: len(group) for group in groups for job in group}
        for row, job in zip(self.rows, self.jobs):
            scope = '整源' if job['whole_source'] else '片段'
            frame_text = str(job['process_frames'])
            if job.get('output_frames', job['process_frames']) != job['process_frames']:
                frame_text += f' → {job["output_frames"]}'
            texts = [job['name'], f'V{job["track"]} / {job["color"]}', f'{scope} · {frame_text}',
                     f'{job["model"]} / {size_label(job)} / {job.get("output_fps", job["source_fps"]):g}fps', f'{int(job["progress"])}%',
                     job['status'] + (' · ' + job['detail'] if job['detail'] else '')]
            if shared_counts[job['id']] > 1 and job['source'] and job['status'] != '跳过':
                texts[2] += f' · 共用 {shared_counts[job["id"]]} 处'
            if job['status'] == '等待' and job.get('return_warning'):
                texts[5] += ' · ' + job['return_warning']
            previous = self.row_cache.get(job['id'])
            for index, value in enumerate(texts):
                if previous is None or previous[0][index] != value:
                    row.Text[index] = value
                    row.ToolTip[index] = value
            colors = {'已回填': (0.12, 0.39, 0.24), '失败': (0.50, 0.16, 0.17),
                      '待回填': (0.46, 0.34, 0.10), '解码': (0.12, 0.25, 0.42),
                      '高清处理中': (0.12, 0.25, 0.42), '补帧处理中': (0.12, 0.25, 0.42)}
            red, green, blue = colors.get(job['status'], (0.16, 0.16, 0.16))
            if job['status'] == '等待' and job.get('return_warning'):
                red, green, blue = (0.38, 0.29, 0.10)
            color = (red, green, blue)
            if previous is None or previous[1] != color:
                for index in range(6):
                    row.BackgroundColor[index] = {'R': red, 'G': green, 'B': blue, 'A': 1}
                    row.TextColor[index] = {'R': 0.96, 'G': 0.96, 'B': 0.96, 'A': 1}
            self.row_cache[job['id']] = (texts, color)
        processing_groups = group_jobs([job for job in self.jobs if job['status'] != '跳过'])
        frames = sum(group[0]['process_frames'] for group in processing_groups)
        percent = round(sum(group[0]['process_frames'] * max(job['progress'] for job in group)
                            for group in processing_groups) / frames) if frames else 0
        complete = bool(self.jobs) and all(job['status'] == '已回填' for job in self.jobs)
        fill = '#267c49' if complete else '#287dc4'
        cells = ''
        if percent:
            cells += f'<td width="{percent}%" bgcolor="{fill}">&nbsp;</td>'
        if percent < 100:
            cells += f'<td width="{100-percent}%" bgcolor="#343434">&nbsp;</td>'
        generated = sum(any(job['status'] in ('已回填', '待回填') for job in group) for group in processing_groups)
        progress_text = (f'<table width="100%" cellspacing="0" cellpadding="2"><tr>{cells}</tr></table>'
                         f'<div>文件处理 {percent}%　·　已生成 {generated}/{len(processing_groups)} 个源文件</div>')
        if getattr(self, 'progress_cache', None) != progress_text:
            self.items['Progress'].Text = progress_text
            self.progress_cache = progress_text
        counts = {status: sum(j['status'] == status for j in self.jobs)
                  for status in ('等待', '已回填', '失败', '待回填', '跳过')}
        active = sum(j['status'] in ('解码', '高清处理中', '补帧处理中') for j in self.jobs)
        summary = (f'{len(self.jobs)} 个片段 / {len(processing_groups)} 个可处理源文件　·　已回填 {counts["已回填"]}　'
                   f'等待 {counts["等待"]}　处理中 {active}　待回填 {counts["待回填"]}　失败 {counts["失败"]}　跳过 {counts["跳过"]}'
                   if self.jobs else '队列为空：先设置参数，再扫描筛选片段或检测低清片段。')
        review = sum(j['status'] == '已回填' and j.get('manual_review', False) for j in self.jobs)
        if review:
            summary += f'　·　需人工检查 {review} 处（变速／帧率映射）'
        self.set_ui('QueueSummary', 'Text', summary)
        self.update_actions()

    def set_ui(self, key, attribute, value):
        if not hasattr(self, 'ui_cache'):
            self.ui_cache = {}
        cache_key = (key, attribute)
        if self.ui_cache.get(cache_key) != value:
            setattr(self.items[key], attribute, value)
            self.ui_cache[cache_key] = value

    def update_actions(self):
        selected = [j for j in self.jobs if j['id'] in getattr(self, 'selected_ids', set())]
        waiting = sum(j['status'] == '等待' for j in self.jobs)
        selected_waiting = sum(j['status'] == '等待' for j in selected)
        for key, enabled in {
            'Start': not self.running and waiting > 0,
            'StartSelected': not self.running and selected_waiting > 0,
            'Remove': not self.running and bool(selected),
            'Folder': bool(selected), 'Log': bool(selected and selected[0].get('output')),
            'Retry': not self.running and any(j['status'] in ('失败', '待回填') for j in self.jobs),
            'ShowDetails': bool(selected),
        }.items():
            self.set_ui(key, 'Enabled', enabled)
        self.set_ui('Start', 'Text', f'开始全部等待项（{waiting} 处）')
        self.set_ui('StartSelected', 'Text', f'处理选中（{selected_waiting} 处）' if selected else '处理选中片段')
        self.set_ui('ShowDetails', 'Text', f'片段详情（{len(selected)} 处）' if selected else '片段详情')

    def fit_layout(self, event=None):
        # UIManager can allocate less than a Tree's requested minimum height.
        # Reserve the queue explicitly when optional panels are expanded.
        root_keys = ['ContextRow', 'SettingsSection', 'SourceSection', 'QueueHeader', 'QueueSummary',
                     'Details', 'ToolsGroup', 'Progress', 'ActionBar', 'Status']
        visible = [self.items[key] for key in root_keys if not self.items[key].Hidden]
        required = 20 + 120 + 8 * len(visible) + sum(item.Geometry[4] for item in visible)
        minimum = [960, max(720, int(required))]
        if getattr(self, 'minimum_cache', None) != minimum:
            self.win.MinimumSize = minimum
            self.minimum_cache = minimum
        geometry = self.win.Geometry
        # Resolve recomputes Window.MinimumSize from its own layout and may
        # discard this property. Enforce the measured content size on Resize.
        if geometry[3] < minimum[0] or geometry[4] < minimum[1]:
            self.win.Resize([max(geometry[3], minimum[0]), max(geometry[4], minimum[1])])
        available = max(700, int(self.items['Queue'].Geometry[3]) - 26)
        widths = tuple(int(available * fraction) for fraction in (0.23, 0.10, 0.15, 0.17, 0.07, 0.28))
        if getattr(self, 'column_width_cache', None) != widths:
            for index, width in enumerate(widths):
                self.items['Queue'].ColumnWidth[index] = width
            self.column_width_cache = widths

    def toggle_tools(self, event=None):
        self.items['ToolsGroup'].Hidden = not self.items['MoreTools'].Checked
        self.win.RecalcLayout()
        self.fit_layout()

    def output_summary(self):
        source = self.items['SourceOutput'].Checked
        path = self.items['Output'].Text
        self.set_ui('OutputSummary', 'Text', '输出：原视频所在文件夹　·　新文件名，上方新轨道回填' if source else '输出：自定义目录　·　展开“输出与模型说明”查看路径')
        self.set_ui('OutputSummary', 'ToolTip', '分别保存在每个源文件旁。' if source else path)

    def remove(self, event=None):
        if self.running:
            return
        before = len(self.jobs)
        self.jobs = [job for row, job in zip(self.rows, self.jobs) if not row.Selected]
        self.redraw()
        self.persist()
        self.items['Status'].Text = f'已移出 {before-len(self.jobs)} 项，队列剩余 {len(self.jobs)} 项；时间线片段和输出文件保留。'

    def selected_job(self):
        return next((job for row, job in zip(self.rows, self.jobs) if row.Selected), None)

    def show_details(self, event=None):
        job = self.selected_job()
        self.selected_ids = {item['id'] for row, item in zip(self.rows, self.jobs) if row.Selected}
        self.update_actions()
        self.items['Details'].Hidden = job is None or not self.items['ShowDetails'].Checked
        if job:
            self.set_ui('Details', 'PlainText', f'源文件  {job["source"]}\n输出  {job["output"] or "开始后生成"}\n'
                                               f'状态  {job["status"]}  {job["detail"]}\n{job.get("return_warning", "")}')
        if event:
            self.win.RecalcLayout()
            self.fit_layout()

    def open_output(self, event=None):
        job = self.selected_job()
        if not job:
            raise RuntimeError('请先选中一个队列片段。')
        folder = Path(job['output']).parent if job['output'] else Path(job['source']).parent
        os.startfile(str(folder))

    def open_log(self, event=None):
        job = self.selected_job()
        if not job or not job['output']:
            raise RuntimeError('请选择已开始处理的片段。')
        path = Path(job['output']).with_suffix('.log')
        if not path.is_file():
            raise RuntimeError('这个片段尚未生成日志。')
        os.startfile(str(path))

    def persist(self):
        if self.project and self.timeline:
            project_id = getattr(self, 'queue_project_id', None) or self.project.GetUniqueId()
            timeline_id = getattr(self, 'queue_timeline_id', None) or self.timeline.GetUniqueId()
            if not project_id or not timeline_id:
                raise RuntimeError('目标项目已关闭且缺少队列标识，保留已有队列文件，请重新打开目标项目。')
            save_json(self.state_path, {'project_id': project_id,
                                       'timeline_id': timeline_id, 'batch_id': self.batch_id,
                                       'jobs': self.jobs})

    def restore_queue(self, event=None):
        if not self.state_path.exists():
            return
        state = json.loads(self.state_path.read_text(encoding='utf-8'))
        project = self.resolve.GetProjectManager().GetCurrentProject()
        if state['project_id'] != project.GetUniqueId():
            return
        timelines = [project.GetTimelineByIndex(i) for i in range(1, project.GetTimelineCount() + 1)]
        timeline = next((t for t in timelines if t.GetUniqueId() == state['timeline_id']), None)
        if not timeline:
            return
        self.project, self.timeline, self.batch_id = project, timeline, state['batch_id']
        self.queue_project_id, self.queue_timeline_id = state['project_id'], state['timeline_id']
        self.jobs = state['jobs']
        for job in self.jobs:
            job.setdefault('process_frames', job['duration'])
            job.setdefault('whole_source', False)
            job.setdefault('source_end_raw', job['source_end'] - 1)
            job.setdefault('output_fps', job['source_fps'])
            job.setdefault('output_frames', job['process_frames'])
            job.setdefault('interpolation', '')
            job.setdefault('backend', 'ffmpeg')
            job['return_warning'] = mapping_warning(job)
            if job['status'] in ('解码', '高清处理中', '补帧处理中'):
                job['status'], job['detail'] = '失败', '上次运行中断，可重试'
        self.redraw()
        self.items['Status'].Text = f'已恢复 {timeline.GetName()} 的上次队列。扫描片段可创建新队列。'

    def start_selected(self, event=None):
        ids = {job['id'] for row, job in zip(self.rows, self.jobs) if row.Selected}
        if not ids:
            raise RuntimeError('请先在队列中选中要处理的片段。')
        self.start(selected_ids=ids)

    def start(self, event=None, selected_ids=None):
        if self.running:
            return
        pending = [job for job in self.jobs if job['status'] == '等待'
                   and (selected_ids is None or job['id'] in selected_ids)]
        if not pending:
            raise RuntimeError('队列中没有等待项，请先扫描片段。')
        for key in ('topaz', 'ffmpeg', 'ffprobe'):
            if not Path(self.config[key]).is_file():
                raise RuntimeError(f'未找到 {key}，请检查 settings.json。')
        if self.resolve.GetProjectManager().GetCurrentProject().GetUniqueId() != self.project.GetUniqueId():
            raise RuntimeError('请回到扫描队列时的项目。')
        self.ensure_backup()
        self.capture_conforms([job for job in self.jobs if job['status'] != '已回填'])
        for job in self.jobs:
            if 'render_key' not in job:
                if Path(job['source']).is_file():
                    job['source_signature'] = source_signature(job['source'])
                job['render_key'] = render_key(job)
        pending_ids = {job['id'] for job in pending}
        self.render_groups = {}
        for group in group_jobs(self.jobs):
            waiting = [job for job in group if job['id'] in pending_ids]
            if not waiting:
                continue
            ready = next((job for job in group if job['status'] in ('已回填', '待回填')
                          and job['output'] and Path(job['output']).is_file()), None)
            owner = ready or next((job for job in group if job['output']), waiting[0])
            path = (Path(owner['output']) if owner['output'] else
                    output_path(owner, self.items['Output'].Text, self.items['SourceOutput'].Checked, self.batch_id))
            path.parent.mkdir(parents=True, exist_ok=True)
            for job in waiting:
                job['output'] = str(path)
                job['reuse_output'] = ready is not None
            self.render_groups[waiting[0]['id']] = [job['id'] for job in waiting]
        # Preserve relative video-track stacking even when the first clip is on a higher track.
        for source_track in sorted({job['track'] for job in pending}):
            name = f'Topaz V{source_track} · {self.batch_id}'
            names = [self.timeline.GetTrackName('video', i) for i in range(1, self.timeline.GetTrackCount('video') + 1)]
            if name not in names:
                if not self.timeline.AddTrack('video'):
                    raise RuntimeError('无法新建回填轨道。')
                self.timeline.SetTrackName('video', self.timeline.GetTrackCount('video'), name)
        self.stop.clear()
        self.running = True
        self.set_controls()
        self.persist()
        threading.Thread(target=self.worker, args=(pending,), daemon=True).start()

    def set_controls(self, event=None):
        if event and event.get('who') == 'Advanced' and self.items['Advanced'].Checked:
            self.items['MoreSettings'].Checked = False
        elif event and event.get('who') == 'MoreSettings' and self.items['MoreSettings'].Checked:
            self.items['Advanced'].Checked = False
        for name in ('Track', 'Color', 'Model', 'Scale', 'Scope', 'FPS', 'SourceOutput', 'Auto', 'Output', 'Browse', 'Refresh', 'Scan', 'MarkColor', 'Mark720Color', 'MarkBands', 'MarkLow', 'QueueLow'):
            self.items[name].Enabled = not self.running
        self.items['UndoColor'].Enabled = not self.running and self.color_undo_path.is_file()
        self.items['Stop'].Enabled = self.running
        self.items['Output'].Enabled = not self.running and not self.items['SourceOutput'].Checked
        self.items['Browse'].Enabled = self.items['Output'].Enabled
        self.items['OutputGroup'].Hidden = bool(self.items['SourceOutput'].Checked)
        self.items['MoreSettingsGroup'].Hidden = not self.items['MoreSettings'].Checked
        self.items['InterpolationGroup'].Hidden = self.items['FPS'].CurrentIndex == 0
        self.items['Interpolation'].Enabled = not self.running and self.items['FPS'].CurrentIndex > 0
        self.items['Advanced'].Enabled = True
        index = int(self.items['Model'].CurrentIndex)
        if 0 <= index < len(self.models):
            self.items['Auto'].Enabled = not self.running and self.models[index]['auto']
            legacy = self.models[index]['backend'] == 'ffmpeg'
            self.items['ModelInfo'].Hidden = legacy and not self.items['MoreSettings'].Checked
            self.items['ParameterGroup'].Hidden = not self.items['Advanced'].Checked or not legacy
            self.items['Blend'].Enabled = not self.running and legacy
            for slot in range(6):
                self.items[f'Param{slot}'].Enabled = not self.running and legacy and not self.items['Auto'].Checked
        self.output_summary()
        self.update_actions()
        self.win.RecalcLayout()
        self.fit_layout()

    def request_stop(self, event=None):
        self.stop.set()
        self.items['Status'].Text = '当前源文件及其本次处理位置完成后停止，其余等待项保留。'

    def post(self, message):
        if message[0] == 'progress':
            for job_id in self.render_groups.get(message[1], [message[1]]):
                self.messages.put((message[0], job_id, *message[2:]))
        else:
            self.messages.put(message)

    def run_command(self, command, log, env, job, stage):
        with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=log, env=env,
                              text=True, encoding='utf-8', errors='replace', creationflags=HIDDEN) as process:
            last_update = 0
            for line in process.stdout:
                if line.startswith('frame=') and time.monotonic() - last_update > 0.4:
                    frames = int(line.split('=', 1)[1])
                    denominator = job['output_frames'] if stage == '补帧处理中' else job['process_frames']
                    fraction = min(1, frames / denominator)
                    if stage == '解码':
                        progress = fraction * 10
                    elif stage == '补帧处理中':
                        progress = 65 + fraction * 34
                    else:
                        progress = 10 + fraction * (55 if job['interpolation'] else 89)
                    self.post(('progress', job['id'], stage, progress))
                    last_update = time.monotonic()
            if process.wait() != 0:
                raise RuntimeError(f'{stage}进程退出，代码 {process.returncode}。')

    def worker(self, pending):
        try:
            for group in group_jobs(pending):
                if self.stop.is_set():
                    break
                job = group[0]
                try:
                    if job.get('source_signature') and source_signature(job['source']) != job['source_signature']:
                        raise RuntimeError('源文件在扫描后被修改，请重新扫描。')
                    if job.get('reuse_output'):
                        self.validate_output(job, Path(job['output']), probe(self.config, job['source']))
                    else:
                        self.process_job(job)
                    for placement in group:
                        self.post(('complete', placement['id']))
                except Exception as exc:
                    message = str(exc)
                    log = Path(job['output']).with_suffix('.log')
                    if log.is_file():
                        lines = log.read_text(encoding='utf-8', errors='replace').splitlines()
                        meaningful = [line.strip() for line in lines if any(word in line.lower()
                                      for word in ('error', 'failed', 'not found', 'out of memory', 'permission denied'))]
                        text = '\n'.join(lines).lower()
                        if 'no such file or directory' in text:
                            message += ' 源文件或所需文件不存在，请检查文件路径。'
                        elif 'out of memory' in text:
                            message += ' 显存或内存不足。'
                        elif 'permission denied' in text:
                            message += ' 文件访问被拒绝，请检查输出目录权限。'
                        elif 'no space left' in text:
                            message += ' 输出磁盘空间不足。'
                        elif 'model file not found' in text:
                            message += ' 模型权重缺失，请在 Topaz 中检查模型下载。'
                        if meaningful:
                            message += ' ' + meaningful[-1][:350]
                    for placement in group:
                        self.post(('error', placement['id'], message))
        finally:
            self.post(('finished',))

    def process_job(self, job):
        output = Path(job['output'])
        intermediate = output.with_suffix('.input.mkv')
        partial = output.with_suffix('.partial.mov')
        env = dict(os.environ, TVAI_MODEL_DIR=self.config['metadata'], TVAI_MODEL_DATA_DIR=self.config['weights'])
        trim = 'setpts=PTS-STARTPTS'
        if not job['whole_source']:
            trim = f'trim=start_frame={job["source_start"]}:end_frame={job["source_end"]},setpts=PTS-STARTPTS'
        with output.with_suffix('.log').open('w', encoding='utf-8') as log:
            self.post(('progress', job['id'], '解码', 0))
            self.run_command([self.config['ffmpeg'], '-hide_banner', '-nostdin', '-y', '-loglevel', 'warning',
                              '-i', job['source'], '-vf', trim, '-frames:v', str(job['process_frames']),
                              '-an', '-c:v', 'ffv1', '-progress', 'pipe:1', str(intermediate)], log, env, job, '解码')
            self.post(('progress', job['id'], '高清处理中', 10))
            enhanced = output.with_suffix('.enhanced.mov') if job['interpolation'] else partial
            source_info = probe(self.config, intermediate)
            if job['backend'] == 'neuroserver':
                neural_output = output.with_suffix('.neural.mov') if job.get('target_width') else enhanced
                self.run_neuroserver(job, intermediate, neural_output, source_info, env, log)
                if job.get('target_width'):
                    self.run_command([self.config['ffmpeg'], '-hide_banner', '-nostdin', '-y', '-loglevel', 'warning',
                                      '-i', str(neural_output), '-vf', fixed_size_filter(source_info, job),
                                      '-frames:v', str(job['process_frames']), '-an', '-c:v', 'prores_ks',
                                      '-profile:v', '3', '-pix_fmt', 'yuv422p10le', '-progress', 'pipe:1', str(enhanced)],
                                     log, env, job, '高清处理中')
                    neural_output.unlink(missing_ok=True)
            else:
                ai_scale = job['scale']
                if job.get('target_width'):
                    fitted_w, fitted_h = fitted_dimensions(source_info, job)
                    required = max(fitted_w / source_info['width'], fitted_h / source_info['height'])
                    ai_scale = next((value for value in (1, 2, 4) if value >= required), 4)
                enhancement = f'tvai_up=model={job["model"]}:scale={ai_scale}:device=0:download=0:vram=0.7'
                if job['auto']:
                    enhancement += ':estimate=8'
                for key, value in job.get('parameters', {}).items():
                    enhancement += f':{key}={value:g}'
                if job.get('target_width'):
                    enhancement += ',' + fixed_size_filter(source_info, job)
                self.run_command([self.config['topaz'], '-hide_banner', '-nostdin', '-y', '-loglevel', 'warning',
                                  '-i', str(intermediate), '-vf', enhancement, '-frames:v', str(job['process_frames']),
                                  '-an', '-c:v', 'prores_ks', '-profile:v', '3', '-pix_fmt', 'yuv422p10le',
                                  '-progress', 'pipe:1', str(enhanced)], log, env, job, '高清处理中')
            if job['interpolation']:
                self.post(('progress', job['id'], '补帧处理中', 65))
                interpolation = (f'tpad=stop_mode=clone:stop_duration={1/job["source_fps"]},'
                                 f'tvai_fi=model={job["interpolation"]}:fps={job["output_fps"]}:slowmo=1:rdt=-0.01:device=0:download=0:vram=0.7')
                self.run_command([self.config['topaz'], '-hide_banner', '-nostdin', '-y', '-loglevel', 'warning',
                                  '-i', str(enhanced), '-vf', interpolation, '-frames:v', str(job['output_frames']),
                                  '-an', '-c:v', 'prores_ks', '-profile:v', '3', '-pix_fmt', 'yuv422p10le',
                                  '-r', str(job['output_fps']), '-progress', 'pipe:1', str(partial)], log, env, job, '补帧处理中')
        source_info = probe(self.config, intermediate)
        self.validate_output(job, partial, source_info)
        partial.replace(output)
        intermediate.unlink(missing_ok=True)
        if job['interpolation']:
            enhanced.unlink(missing_ok=True)

    def validate_output(self, job, output, source_info):
        result = probe(self.config, output)
        numerator, denominator = map(int, result['r_frame_rate'].split('/'))
        if int(result.get('nb_frames', 0)) != job['output_frames'] or abs(numerator / denominator - job['output_fps']) > 0.01:
            raise RuntimeError('输出帧数或帧率不符，已保留文件供检查。')
        if (result['width'], result['height']) != output_dimensions(source_info, job):
            raise RuntimeError(f'输出分辨率与设置 {size_label(job)} 不符，已保留文件供检查。')

    def run_neuroserver(self, job, source, destination, source_info, env, log):
        runner = Path(self.config['topaz']).parent / 'neuroserver' / 'neuroserver.exe'
        neural_env = dict(env, TOPAZ_MODEL_STORE=str(Path(self.config['weights']) / 'models'), TOPAZ_RUNNER_DIR=str(runner.parent))
        # The bundled service loads its own Python and CUDA environment from its working directory.
        neural_env.pop('PYTHONPATH', None)
        neural_env.pop('PYTHONHOME', None)
        neural_env.pop('PYTHON3HOME', None)
        neural_env['PATH'] = str(runner.parent.parent) + os.pathsep + neural_env.get('PATH', '')
        width, height = output_dimensions(source_info, job)
        if job.get('target_width'):
            width, height = fitted_dimensions(source_info, job)
        command = [str(runner), '--once', '--input-path', str(source), '--output-path', str(destination),
                   '--start-frame-idx', '0', '--end-frame-idx', str(job['process_frames'] - 1),
                   '--max-gpu-mem', '16', '--filters', json.dumps([{'model': 'slp-26', 'softness': 1}]),
                   '--output-width', str(width),
                   '--output-height', str(height),
                   '--upscale-factor', str(job['scale']), '--ffmpeg-preproc-filters', '',
                   '--ffmpeg-encoding', '-c:v prores_ks -profile:v 3 -pix_fmt yuv422p10le',
                   '--videoai-metadata', 'Enhanced using Starlight Precise 2.6']
        with subprocess.Popen(command, cwd=runner.parent, env=neural_env, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace',
                              creationflags=HIDDEN) as process:
            for line in process.stdout:
                log.write(line)
                log.flush()
                match = re.search(r'"progress"\s*:\s*([0-9.]+)', line)
                if match:
                    progress = 10 + min(100, float(match.group(1))) * (0.55 if job['interpolation'] else 0.89)
                    self.post(('progress', job['id'], '高清处理中', progress))
            if process.wait() != 0:
                raise RuntimeError('星光模型服务运行失败，请查看输出文件旁的 .log 日志。')

    def drain(self, event=None):
        if self.messages.empty():
            return
        while not self.messages.empty():
            message = self.messages.get_nowait()
            if message[0] == 'finished':
                self.running = False
                self.set_controls()
                if self.close_requested:
                    self.close()
                    return
                continue
            job = next(job for job in self.jobs if job['id'] == message[1])
            if message[0] == 'progress':
                job['status'], job['progress'] = message[2], message[3]
            elif message[0] == 'error':
                job['status'], job['detail'] = '失败', message[2]
            elif message[0] == 'complete':
                job['status'], job['progress'] = '待回填', 100
                try:
                    self.return_clip(job)
                except Exception as exc:
                    job['detail'] = str(exc)
            self.persist()
        self.update_rows()
        self.show_details()
        done = sum(job['status'] == '已回填' for job in self.jobs)
        failed = sum(job['status'] in ('失败', '待回填', '跳过') for job in self.jobs)
        state = ('完成当前源文件后自动关闭' if self.close_requested and self.running else
                 '完成当前源文件后停止' if self.stop.is_set() and self.running else
                 '运行中' if self.running else '队列已停止')
        self.items['Status'].Text = (f'{state} · '
                                     f'{len(group_jobs(self.jobs))} 个独立处理任务 · 已回填 {done}/{len(self.jobs)} 处 · 待检查 {failed} 处')

    def return_clip(self, job):
        current_project = self.resolve.GetProjectManager().GetCurrentProject()
        if current_project.GetUniqueId() != self.project.GetUniqueId():
            raise RuntimeError('请返回原项目，点击重试回填。')
        source = None
        for track in range(1, self.timeline.GetTrackCount('video') + 1):
            for item in self.timeline.GetItemListInTrack('video', track):
                markers = item.GetMarkers() or {}
                if any(marker.get('customData') == job['id'] for marker in markers.values()):
                    job['returned_id'], job['status'] = item.GetUniqueId(), '已回填'
                    job['detail'] = REVIEW_NOTICE if job.get('manual_review') else ''
                    return
                if item.GetUniqueId() == job['clip_id']:
                    source = item
        if (not source or int(source.GetStart()) != job['start']
                or int(source.GetDuration()) != job['duration']
                or int(source.GetSourceStartFrame()) != job['source_start']
                or int(source.GetSourceEndFrame()) != job['source_end_raw']
                or source.GetMediaPoolItem().GetClipProperty('File Path') != job['source']):
            raise RuntimeError('原片段已移动、修剪或删除，输出保留；重新扫描当前时间线。')
        if job['whole_source']:
            # Also detect speed ramps whose average speed is 100%; endpoints
            # alone cannot distinguish them from an ordinary clip.
            self.capture_conforms([job])
            if not job.get('conform_template'):
                raise RuntimeError(job.get('conform_error', '无法核对源片段时间映射，高清文件已保留。'))
            template = ET.parse(job['conform_template'])
            job['has_time_remap'] = template.find(".//effect[effectid='timeremap']") is not None
        name = f'Topaz V{job["track"]} · {self.batch_id}'
        track = next((i for i in range(1, self.timeline.GetTrackCount('video') + 1)
                      if self.timeline.GetTrackName('video', i) == name), None)
        if track is None:
            # Append output tracks above all existing tracks, without shifting source track indexes.
            if not self.timeline.AddTrack('video'):
                raise RuntimeError('无法新建回填轨道。')
            track = self.timeline.GetTrackCount('video')
            self.timeline.SetTrackName('video', track, name)
        for item in self.timeline.GetItemListInTrack('video', track):
            if item.GetStart() < job['start'] + job['duration'] and item.GetEnd() > job['start']:
                raise RuntimeError('目标位置已有片段，输出保留，请清理该测试输出轨道后重试。')
        media_pool = self.project.GetMediaPool()
        previous_folder = media_pool.GetCurrentFolder()
        previous_timeline = self.project.GetCurrentTimeline()
        try:
            root = media_pool.GetRootFolder()
            folder = next((f for f in root.GetSubFolderList() if f.GetName() == 'Topaz 高清'), None)
            folder = folder or media_pool.AddSubFolder(root, 'Topaz 高清')
            media_pool.SetCurrentFolder(folder)
            media = media_pool.ImportMedia([job['output']])
            if not media:
                raise RuntimeError('高清文件导入失败。')
            media[0].SetClipProperty('Input Color Space', source.GetMediaPoolItem().GetClipProperty('Input Color Space'))
            self.project.SetCurrentTimeline(self.timeline)
            first_frame = round(job['source_start'] * job['output_fps'] / job['source_fps']) if job['whole_source'] else 0
            if job['whole_source'] and job.get('source_left_offset') is not None:
                first_frame = round(job['source_left_offset'] * job['output_fps'] / job['fps'])
            original_frames = round(job['duration'] * job['source_fps'] / job['fps'])
            retimed = job.get('has_time_remap', False) or abs(original_frames - (job['source_end'] - job['source_start'])) > 1
            item = None
            if not retimed:
                # Mixed frame rates quantize source endpoints differently in Resolve.
                # Check nearby endpoints and retain only an exact placement.
                span = job['duration'] * job['output_fps'] / job['fps']
                ends = [first_frame + round(span), first_frame + int(span) + 1,
                        first_frame + max(1, int(span) - 1)]
                for end in dict.fromkeys(ends):
                    added = media_pool.AppendToTimeline([{'mediaPoolItem': media[0], 'mediaType': 1,
                        'startFrame': first_frame, 'endFrame': end, 'trackIndex': track, 'recordFrame': job['start']}])
                    if not added:
                        continue
                    candidate = added[0]
                    if (int(candidate.GetStart()) == job['start'] and int(candidate.GetDuration()) == job['duration']
                            and source_start_matches(candidate, job, first_frame)):
                        item = candidate
                        job['return_mode'] = '直接视频'
                        break
                    if not self.timeline.DeleteClips([candidate], False):
                        raise RuntimeError('回填校验未通过，无法撤销新增片段，请检查输出轨道。')
            if item is None:
                helper = self.conform_timeline(job)
                self.project.SetCurrentTimeline(self.timeline)
                added = media_pool.AppendToTimeline([{'mediaPoolItem': helper.GetMediaPoolItem(), 'mediaType': 1,
                    'startFrame': 0, 'endFrame': job['duration'], 'trackIndex': track, 'recordFrame': job['start']}])
                if not added:
                    raise RuntimeError('时间映射片段回填失败，高清文件已保留。')
                item = added[0]
                job['return_mode'] = '保留时间映射'
                job['manual_review'] = True
                if int(item.GetStart()) != job['start'] or int(item.GetDuration()) != job['duration']:
                    self.timeline.DeleteClips([item], False)
                    raise RuntimeError('时间映射回填帧位或长度校验失败。')
            notice = REVIEW_NOTICE if job.get('manual_review') else ''
            if not item.AddMarker(0, 'Yellow' if notice else 'Cyan',
                                  'Topaz · 需人工检查' if notice else 'Topaz ' + job['model'],
                                  size_label(job) + ('\n' + notice if notice else ''), 1, job['id']):
                self.timeline.DeleteClips([item], False)
                raise RuntimeError('无法写入回填标记，已撤销此片段。')
            job['returned_id'] = item.GetUniqueId()
            if job['color'] != '无颜色':
                item.SetClipColor(job['color'])
            job['status'], job['detail'] = '已回填', notice
            job['return_warning'] = notice
            self.resolve.GetProjectManager().SaveProject()
        finally:
            if previous_timeline:
                self.project.SetCurrentTimeline(previous_timeline)
            if previous_folder:
                media_pool.SetCurrentFolder(previous_folder)

    def ensure_backup(self):
        folder = ROOT / 'backups'
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / (self.batch_id + '_before.drt')
        if not path.is_file():
            if not self.timeline.Export(str(path), self.resolve.EXPORT_DRT):
                raise RuntimeError('无法备份目标时间线，队列尚未启动。请检查备份目录。')
            if not path.is_file() or path.stat().st_size == 0:
                raise RuntimeError('时间线备份文件不完整，队列尚未启动。')

    def capture_conforms(self, jobs):
        needed = [job for job in jobs if job['whole_source']
                  and not (job.get('conform_template') and Path(job['conform_template']).is_file())]
        if not needed:
            return
        folder = ROOT / 'conform' / self.batch_id
        folder.mkdir(parents=True, exist_ok=True)
        snapshot = folder / 'source.xml'
        if not self.timeline.Export(str(snapshot), self.resolve.EXPORT_FCP_7_XML):
            raise RuntimeError('无法保存源时间线的时间映射信息，已停止启动。')
        sequence = ET.parse(snapshot).getroot().find('sequence')
        files = {file.get('id'): file for file in sequence.iter('file') if file.find('pathurl') is not None}
        tracks = sequence.findall('./media/video/track')
        timeline_start = int(self.timeline.GetStartFrame())
        for job in needed:
            candidates = [clip for clip in tracks[job['track'] - 1].findall('clipitem')
                          if int(clip.findtext('start', '-1')) == job['start'] - timeline_start]
            selected = None
            for clip in candidates:
                file = files.get(clip.find('file').get('id')) if clip.find('file') is not None else None
                if file is None:
                    continue
                url = urlparse(file.findtext('pathurl', ''))
                path = unquote(url.path).lstrip('/')
                if url.netloc and url.netloc != 'localhost':
                    path = '//' + url.netloc + '/' + path
                if os.path.normcase(os.path.normpath(path)) == os.path.normcase(os.path.normpath(job['source'])):
                    selected = copy.deepcopy(clip)
                    selected.remove(selected.find('file'))
                    selected.append(copy.deepcopy(file))
                    break
            if selected is None:
                job['conform_error'] = '无法匹配源片段的时间映射，高清文件会保留供检查。'
                continue
            job['has_time_remap'] = selected.find("filter/effect[effectid='timeremap']") is not None
            job['return_warning'] = mapping_warning(job)
            selected.find('start').text = '0'
            selected.find('end').text = str(job['duration'])
            for node in list(selected):
                if node.tag == 'link' or (node.tag == 'filter' and node.findtext('./effect/effectid') != 'timeremap'):
                    selected.remove(node)
            seq = copy.deepcopy(sequence)
            seq.find('name').text = 'Topaz 时间映射 ' + job['id'][:8]
            seq.find('duration').text = str(job['duration'])
            seq.find('timecode/frame').text = '0'
            seq.find('timecode/string').text = '00:00:00:00'
            media = seq.find('media')
            video = media.find('video')
            for node in list(video):
                if node.tag == 'track':
                    video.remove(node)
            ET.SubElement(video, 'track').append(selected)
            for audio in media.findall('audio'):
                media.remove(audio)
            document = ET.Element('xmeml', {'version': '5'})
            document.append(seq)
            path = folder / (job['id'] + '.xml')
            ET.ElementTree(document).write(path, encoding='utf-8', xml_declaration=True)
            job['conform_template'] = str(path)

    def conform_timeline(self, job):
        if not job['whole_source']:
            raise RuntimeError('变速映射回填需要整源模式，高清文件已保留。')
        for index in range(1, self.project.GetTimelineCount() + 1):
            timeline = self.project.GetTimelineByIndex(index)
            if timeline.GetUniqueId() == job.get('conform_timeline_id'):
                clips = timeline.GetItemListInTrack('video', 1)
                if len(clips) == 1 and conform_matches(clips[0], job):
                    return timeline
        self.capture_conforms([job])
        if not job.get('conform_template'):
            raise RuntimeError(job.get('conform_error', '缺少源时间映射信息。'))
        document = ET.parse(job['conform_template'])
        info = probe(self.config, job['output'])
        prepare_conform_document(document, job, info)
        path = Path(job['conform_template']).with_suffix('.output.xml')
        document.write(path, encoding='utf-8', xml_declaration=True)
        pool = self.project.GetMediaPool()
        folder = pool.GetCurrentFolder()
        helper_name = '时间映射（回填引用，请保留）'
        subfolder = next((f for f in folder.GetSubFolderList() if f.GetName() == helper_name), None)
        subfolder = subfolder or pool.AddSubFolder(folder, helper_name)
        pool.SetCurrentFolder(subfolder)
        try:
            def import_checked(tree, suffix):
                candidate_path = path.with_name(path.stem + suffix + '.xml')
                tree.write(candidate_path, encoding='utf-8', xml_declaration=True)
                timeline_ids = {self.project.GetTimelineByIndex(i).GetUniqueId()
                                for i in range(1, self.project.GetTimelineCount() + 1)}
                candidate = pool.ImportTimelineFromFile(str(candidate_path),
                    {'timelineName': f'Topaz 校准 {job["id"][:8]} {uuid.uuid4().hex[:6]}'})
                if not candidate:
                    raise RuntimeError('时间映射导入失败，高清文件已保留。')
                after_ids = {self.project.GetTimelineByIndex(i).GetUniqueId()
                             for i in range(1, self.project.GetTimelineCount() + 1)}
                if not timeline_ids.issubset(after_ids) or candidate.GetUniqueId() in timeline_ids:
                    raise RuntimeError('时间线列表出现异常变化，已停止回填；请检查启动前备份。')
                # ImportTimelineFromFile already imports into the current bin.
                # Moving that same item again while Resolve updates its bin rows
                # can trigger a native UiBinWidgetTableRowItem assertion.
                imported_id = candidate.GetMediaPoolItem().GetUniqueId()
                if imported_id not in {clip.GetUniqueId() for clip in subfolder.GetClipList()}:
                    raise RuntimeError('映射未导入预期的专用素材夹，已停止回填。')
                clips = candidate.GetItemListInTrack('video', 1)
                valid = len(clips) == 1 and conform_matches(clips[0], job)
                if valid and job['output_fps'] != job['source_fps']:
                    check_path = candidate_path.with_suffix('.verified.xml')
                    if not (candidate.Export(str(check_path), self.resolve.EXPORT_FCP_7_XML)
                            and conform_curve_matches(tree, ET.parse(check_path), job)):
                        candidate.SetName('Topaz 映射待检查 ' + job['id'][:8])
                        raise RuntimeError('变速曲线校验未通过，未回填；高清文件与映射已保留供检查。')
                actual_in = int(clips[0].GetSourceStartFrame()) if clips else None
                if not valid:
                    # Keep rejected candidates in the helper bin. Never delete timelines.
                    candidate.SetName('Topaz 校准备选 ' + uuid.uuid4().hex[:8])
                return candidate if valid else None, actual_in

            timeline, actual_in = import_checked(document, '')
            if timeline is None and actual_in is not None:
                # Resolve's FCP7 import quantizes subframe source positions. Keep
                # the curve slope and calibrate only its subframe origin.
                expected_in = job['source_start'] * job['output_fps'] / job['source_fps']
                sign = 1 if expected_in > actual_in else -1
                graph_path = "./sequence/media/video/track/clipitem/filter/effect[effectid='timeremap']/parameter[parameterid='graphdict']"
                has_graph = document.find(graph_path) is not None
                offsets = [sign * x for x in ([0.25, 0.5, 0.75, 1, 1.5, 2] if has_graph else [1, 2, 3])]
                for number, offset in enumerate(offsets, 1):
                    adjusted = copy.deepcopy(document)
                    if has_graph:
                        graph = adjusted.find(graph_path)
                        for value in graph.findall('./keyframe/value'):
                            value.text = str(float(value.text) + offset * job['fps'] / job['output_fps'])
                    else:
                        clip = adjusted.find('./sequence/media/video/track/clipitem')
                        for tag in ('in', 'out'):
                            clip.find(tag).text = str(int(clip.findtext(tag)) + int(offset))
                    timeline, _ = import_checked(adjusted, f'.align{number}')
                    if timeline:
                        job['conform_origin_adjustment'] = offset
                        break
            if timeline is None:
                raise RuntimeError('时间映射源入点或长度校验未通过，高清文件已保留。')
            job['conform_timeline_id'] = timeline.GetUniqueId()
            timeline.SetName(f'{Path(job["name"]).stem} · 高清{job["scale"]}× · {job["id"][:6]}')
            return timeline
        finally:
            pool.SetCurrentFolder(folder)

    def retry(self, event=None):
        if self.running:
            return
        retry_ids = set()
        for job in self.jobs:
            if job['status'] == '待回填':
                try:
                    self.return_clip(job)
                except Exception as exc:
                    job['detail'] = str(exc)
            elif job['status'] == '失败':
                job['status'], job['detail'], job['progress'] = '等待', '', 0
                retry_ids.add(job['id'])
        self.update_rows()
        self.persist()
        if retry_ids:
            self.start(selected_ids=retry_ids)
        else:
            self.items['Status'].Text = '回填检查完成；其余等待项未启动。'

    def close(self, event=None):
        if self.running:
            self.close_requested = True
            self.request_stop()
            self.items['Status'].Text = '当前源文件完成后自动关闭面板，其余等待任务保留。'
            return
        self.persist()
        self.closing = True
        self.dispatcher.ExitLoop()

    def run(self):
        self.win.Show()
        ticker = subprocess.Popen([sys.executable, str(Path(__file__)), '--ticker', WINDOW_ID], creationflags=HIDDEN)
        try:
            # UIManager shares its event queue with other Resolve script windows.
            # UIDispatcher.RunLoop dispatches foreign windows too and raises KeyError.
            while not self.closing:
                event = self.ui.GetEvent(True)
                if event and event.get('window') == WINDOW_ID:
                    self.dispatcher.Dispatch(event)
        finally:
            ticker.terminate()
            ticker.wait(timeout=5)
            self.win.Hidden = True
            self.win.Hide()


def main():
    global WINDOW_ID
    resolve = bmd.scriptapp('Resolve')
    if not resolve:
        raise RuntimeError('请先启动 DaVinci Resolve Studio。')
    # A window can outlive a crashed external script. A process-held lock is the
    # source of truth for single instancing, and is released by Windows on exit.
    with (ROOT / 'panel.lock').open('a+b') as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            for _ in range(10):
                if (ROOT / 'active_instance.json').is_file():
                    break
                time.sleep(0.1)
            state = json.loads((ROOT / 'active_instance.json').read_text(encoding='utf-8'))
            existing = resolve.Fusion().UIManager.FindWindow(state['window_id'])
            if existing:
                existing.Show()
                existing.Raise()
            return
        try:
            instance_path = ROOT / 'active_instance.json'
            # Retire the pre-single-instance windows left by earlier versions.
            for old_window in (resolve.Fusion().UIManager.FindWindows(WINDOW_ID) or {}).values():
                old_window.Hidden = True
                old_window.Enabled = False
            if instance_path.is_file():
                state = json.loads(instance_path.read_text(encoding='utf-8'))
                existing = resolve.Fusion().UIManager.FindWindow(state['window_id'])
                if existing:
                    existing.Hidden = True
            # Unique IDs keep stale remote window references and queued Close
            # events from being mistaken for the newly opened panel.
            WINDOW_ID += '_' + uuid.uuid4().hex[:12]
            save_json(instance_path, {'window_id': WINDOW_ID, 'pid': os.getpid()})
            Panel(resolve).run()
        finally:
            (ROOT / 'active_instance.json').unlink(missing_ok=True)
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def tick_loop():
    """Queue UI events from a separate API connection; UI calls stay off the encode thread."""
    resolve = bmd.scriptapp('Resolve')
    ui = resolve.Fusion().UIManager
    window_id = sys.argv[2]
    while True:
        window = ui.FindWindow(window_id)
        if not window:
            return
        # A renderer crash must not leave an apparently usable, unhandled window.
        with (ROOT / 'panel.lock').open('a+b') as lock:
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                pass
            else:
                window.Hidden = True
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
                return
        ui.QueueEvent(window.Find('Tick'), 'Clicked', {})
        time.sleep(0.7)


if __name__ == '__main__':
    try:
        tick_loop() if '--ticker' in sys.argv else main()
    except Exception as exc:
        (ROOT / 'startup_error.log').write_text(traceback.format_exc(), encoding='utf-8')
        if '--ticker' not in sys.argv:
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, f'{exc}\n\n详细日志：{ROOT / "startup_error.log"}', 'Topaz 批量高清无法启动', 0x10)
        raise
