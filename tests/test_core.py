import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
environment = types.ModuleType('topaz_environment')
environment.load_settings = lambda root: {}
environment.configure_resolve = lambda config: None
with patch.dict(sys.modules, {'topaz_environment': environment,
                             'DaVinciResolveScript': types.ModuleType('DaVinciResolveScript')}):
    import topaz_batch as panel


class CoreTests(unittest.TestCase):
    def test_mixed_rate_inpoint_uses_subframe_time(self):
        job = dict(whole_source=True, source_left_offset=2.085416666666667, fps=25, output_fps=60)
        clip = types.SimpleNamespace(GetLeftOffset=lambda precise: 2.083333333333333,
                                     GetSourceStartFrame=lambda: 4)
        self.assertTrue(panel.source_start_matches(clip, job, 5))
        drifted = types.SimpleNamespace(GetLeftOffset=lambda precise: 2.5, GetSourceStartFrame=lambda: 5)
        self.assertFalse(panel.source_start_matches(drifted, job, 5))
        job.pop('source_left_offset')
        self.assertFalse(panel.source_start_matches(clip, job, 5))

    def test_fixed_size_preserves_display_aspect(self):
        job = dict(scale=1, backend='ffmpeg', target_width=3840, target_height=2160)
        self.assertEqual(panel.fitted_dimensions(dict(width=1920, height=1080), job), (3840, 2160))
        self.assertEqual(panel.fitted_dimensions(dict(width=1080, height=1920), job), (1216, 2160))
        self.assertEqual(panel.fitted_dimensions(dict(width=1440, height=1080, sample_aspect_ratio='4:3'), job), (3840, 2160))
        self.assertEqual(panel.output_dimensions(dict(width=1080, height=1920), job), (3840, 2160))

    def test_dedup_distinguishes_size_but_reuses_full_source(self):
        job = dict(source=str(ROOT/'test_source.mp4'), scale=2, backend='ffmpeg', model='prob-4',
                   whole_source=True, source_start=0, source_end=100, process_frames=100)
        fixed = dict(job, target_width=3840, target_height=2160)
        self.assertNotEqual(panel.render_key(job), panel.render_key(fixed))
        self.assertEqual(panel.render_key(fixed), panel.render_key(dict(fixed, source_start=20, source_end=70)))
        self.assertNotEqual(panel.render_key(dict(fixed, whole_source=False)),
                            panel.render_key(dict(fixed, whole_source=False, source_start=20)))


if __name__ == '__main__':
    unittest.main()
