import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch
from test_core import panel


class Media:
    def __init__(self, key, resolution): self.key, self.resolution = key, resolution
    def GetUniqueId(self): return self.key
    def GetClipProperty(self, field): return self.resolution if field == 'Resolution' else ''


class Clip:
    def __init__(self, key, resolution, color='Blue'):
        self.key, self.color = key, color
        self.media = Media(key, resolution)
        self.fail = False
    def GetUniqueId(self): return self.key
    def GetName(self): return self.key
    def GetMediaPoolItem(self): return self.media
    def GetClipColor(self): return self.color
    def SetClipColor(self, color):
        if self.fail: return False
        self.color = color; return True
    def ClearClipColor(self): return self.SetClipColor('')


class BandTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.patch = patch.object(panel, 'ROOT', self.root); self.patch.start(); self.addCleanup(self.patch.stop)
        self.clips = [Clip('low', '1280x718'), Clip('edge720', '1280x720'),
                      Clip('portrait', '720x1280'), Clip('upper', '1920x1078'),
                      Clip('edge1080', '1920x1080'), Clip('unknown', '')]
        self.timeline = NS(GetTrackCount=lambda kind: 2, GetItemListInTrack=lambda kind, track: self.clips[:3] if track == 1 else self.clips[3:],
                           GetUniqueId=lambda: 'timeline', GetName=lambda: 'Test')
        self.project = NS(GetCurrentTimeline=lambda: self.timeline, GetUniqueId=lambda: 'project', GetName=lambda: 'Project')
        self.manager = NS(GetCurrentProject=lambda: self.project, SaveProject=Mock(return_value=True))
        p = self.p = panel.Panel.__new__(panel.Panel)
        p.resolve = NS(GetProjectManager=lambda: self.manager); p.running=False
        p.config={}; p.jobs=[]; p.project=None; p.timeline=None
        p.color_undo_path=self.root/'undo.json'
        p.items={'MarkColor': NS(CurrentIndex=0), 'Mark720Color': NS(CurrentIndex=1),
                 'Status': NS(Text=''), 'Context': NS(Text='')}
        p.refresh_color_choices=Mock(); p.set_controls=Mock(); p.scan=Mock(return_value=4)

    def test_band_boundaries_unknown_and_undo(self):
        self.p.mark_resolution_bands()
        self.assertEqual([c.color for c in self.clips], ['Orange','Purple','Purple','Purple','Blue','Blue'])
        before=self.p.color_undo_path.read_bytes()
        self.p.mark_resolution_bands()  # no-op does not erase last undo
        self.assertEqual(self.p.color_undo_path.read_bytes(),before)
        self.p.undo_color()
        self.assertEqual([c.color for c in self.clips],['Blue']*6)

    def test_queue_still_includes_both_bands_without_recoloring(self):
        self.p.mark_resolution_bands()
        colors=[c.color for c in self.clips]; undo=self.p.color_undo_path.read_bytes()
        self.p.queue_low_resolution()
        self.assertEqual(self.p.scan.call_args.kwargs['clip_ids'], {'low','edge720','portrait','upper'})
        self.assertEqual([c.color for c in self.clips],colors)
        self.assertEqual(self.p.color_undo_path.read_bytes(),undo)
        self.assertIn('含低于 720P',self.p.items['Status'].Text)

    def test_same_color_rejected_before_changes_but_queue_allowed(self):
        self.p.items['Mark720Color'].CurrentIndex=0
        with self.assertRaisesRegex(RuntimeError,'不同颜色'): self.p.mark_resolution_bands()
        self.assertEqual([c.color for c in self.clips],['Blue']*6)
        self.assertFalse(self.p.color_undo_path.exists())
        self.p.queue_low_resolution(); self.assertTrue(self.p.scan.called)

    def test_uniform_marking_and_manual_change_undo_safety(self):
        self.p.mark_low_resolution()
        self.assertEqual([c.color for c in self.clips],['Purple']*4+['Blue']*2)
        self.clips[0].color='Green'
        self.p.undo_color()
        self.assertEqual([c.color for c in self.clips],['Green']+['Blue']*5)

    def test_color_failure_reported_and_retry_undo_safe(self):
        self.clips[0].fail=True
        self.p.mark_resolution_bands()
        state=json.loads((self.root/'resolution_scan.json').read_text(encoding='utf-8'))
        self.assertEqual([x['clip_id'] for x in state['failed']],['low'])
        self.assertIn('失败 1',self.p.items['Status'].Text)
        self.p.undo_color(); self.assertEqual([c.color for c in self.clips],['Blue']*6)

    def test_pending_other_timeline_queue_blocks_without_changes(self):
        self.p.jobs=[{'status':'等待'}]; self.p.project=NS(GetUniqueId=lambda:'other'); self.p.timeline=self.timeline
        with self.assertRaisesRegex(RuntimeError,'另一时间线'):self.p.queue_low_resolution()
        self.p.scan.assert_not_called(); self.assertEqual([c.color for c in self.clips],['Blue']*6)


if __name__ == '__main__': unittest.main()
