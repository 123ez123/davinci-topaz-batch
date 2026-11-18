import sys,types,unittest,copy,tempfile,json,xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
env=types.ModuleType('topaz_environment');env.load_settings=lambda root:{};env.configure_resolve=lambda config:None
with patch.dict(sys.modules,{'topaz_environment':env,'DaVinciResolveScript':types.ModuleType('DaVinciResolveScript')}):
 import topaz_batch as m

class MappingTests(unittest.TestCase):
 def job(self,**kw):
  return dict(dict(id='test',whole_source=True,fps=25,source_fps=24,output_fps=60,source_start=92,source_end=112,source_end_raw=111,duration=39,output=str(Path('upscaled.mov').resolve())),**kw)
 def test_whole_source_interpolated_retime_is_supported(self):
  warning=m.mapping_warning(self.job())
  self.assertNotIn('只生成文件',warning)
  self.assertIn('人工检查',warning)
 def test_partial_retime_still_requires_whole_source(self):
  self.assertIn('整源',m.mapping_warning(self.job(whole_source=False)))
 def test_xml_metadata_changes_without_scaling_timeline_curve(self):
  tree=ET.ElementTree(ET.fromstring('<xmeml><sequence><media><video><track><clipitem id="original"><rate><timebase>25</timebase><ntsc>FALSE</ntsc></rate><in>193</in><out>232</out><file id="original-file"><name>source.mp4</name><pathurl>file:///source.mp4</pathurl><duration>193</duration><rate><timebase>24</timebase><ntsc>FALSE</ntsc></rate><timecode><rate><timebase>24</timebase><ntsc>FALSE</ntsc></rate></timecode><media><video><duration>193</duration><samplecharacteristics><width>1920</width><height>1080</height></samplecharacteristics></video></media></file><filter><effect><effectid>timeremap</effectid><parameter><parameterid>graphdict</parameterid><keyframe><when>193</when><value>96.5</value></keyframe><keyframe><when>232</when><value>116</value></keyframe></parameter></effect></filter></clipitem></track></video></media></sequence></xmeml>'))
  c=tree.find('.//clipitem');curve=ET.tostring(c.find('filter'))
  m.prepare_conform_document(tree,self.job(),dict(width=3840,height=2160,nb_frames='482',r_frame_rate='60/1'))
  self.assertEqual(curve,ET.tostring(c.find('filter')))
  self.assertEqual(c.findtext('rate/timebase'),'25')
  self.assertEqual(c.findtext('in'),'193')
  self.assertEqual(c.findtext('file/rate/timebase'),'60')
  self.assertEqual(c.findtext('file/duration'),'482')
  self.assertEqual(c.findtext('file/media/video/samplecharacteristics/width'),'3840')
  self.assertNotEqual(c.get('id'),'original')
  self.assertNotEqual(c.find('file').get('id'),'original-file')
 def test_conform_frame_bounds_are_rate_normalized(self):
  candidate=types.SimpleNamespace(GetDuration=lambda:39,GetSourceStartFrame=lambda:231,GetSourceEndFrame=lambda:277,GetMediaPoolItem=lambda:types.SimpleNamespace(GetClipProperty=lambda key: '60.000' if key=='FPS' else self.job()['output']))
  self.assertTrue(m.conform_matches(candidate,self.job()))
  candidate.GetSourceStartFrame=lambda:260
  self.assertFalse(m.conform_matches(candidate,self.job()))
 def test_same_rate_validation_remains_strict(self):
  candidate=types.SimpleNamespace(GetDuration=lambda:39,GetSourceStartFrame=lambda:93,GetSourceEndFrame=lambda:111,GetMediaPoolItem=lambda:types.SimpleNamespace(GetClipProperty=lambda key:'24' if key=='FPS' else self.job()['output']))
  self.assertFalse(m.conform_matches(candidate,self.job(output_fps=24)))

 def test_average_100_percent_curve_is_not_plain_clip(self):
  self.assertIn('人工检查',m.mapping_warning(self.job(duration=20,source_start=0,source_end=19,has_time_remap=True)))
 def test_curve_drift_or_loss_is_rejected(self):
  xml='<xmeml><sequence><media><video><track><clipitem><in>0</in><out>50</out><filter><effect><effectid>timeremap</effectid><parameter><parameterid>graphdict</parameterid><keyframe><when>0</when><value>0</value></keyframe><keyframe><when>25</when><value>5</value></keyframe><keyframe><when>50</when><value>50</value></keyframe></parameter></effect></filter></clipitem></track></video></media></sequence></xmeml>'
  a=ET.ElementTree(ET.fromstring(xml));b=copy.deepcopy(a)
  self.assertTrue(m.conform_curve_matches(a,b,self.job()))
  b.find('.//keyframe/value').text='10'
  self.assertFalse(m.conform_curve_matches(a,b,self.job()))
  b=copy.deepcopy(a);c=b.find('.//clipitem');c.remove(c.find('filter'))
  self.assertFalse(m.conform_curve_matches(a,b,self.job()))
 def test_output_cadence_mismatch_rejected(self):
  tree=ET.ElementTree(ET.fromstring('<xmeml><sequence><media><video><track><clipitem><file><name>x</name><pathurl>x</pathurl></file></clipitem></track></video></media></sequence></xmeml>'))
  with self.assertRaisesRegex(RuntimeError,'帧率'):
   m.prepare_conform_document(tree,self.job(),dict(width=3840,height=2160,r_frame_rate='30/1'))
 def test_missing_reverse_curve_fails_without_guessing(self):
  tree=ET.ElementTree(ET.fromstring('<xmeml><sequence><media><video><track><clipitem><file><name>x</name><pathurl>x</pathurl></file><filter><effect><effectid>timeremap</effectid><parameter><parameterid>reverse</parameterid><value>TRUE</value></parameter></effect></filter></clipitem></track></video></media></sequence></xmeml>'))
  with self.assertRaisesRegex(RuntimeError,'完整变速曲线'):
   m.prepare_conform_document(tree,self.job(),dict(width=3840,height=2160,r_frame_rate='60/1'))

 def test_closed_project_keeps_queue_identity(self):
  obj=object.__new__(m.Panel);obj.project=types.SimpleNamespace(GetUniqueId=lambda:None);obj.timeline=types.SimpleNamespace(GetUniqueId=lambda:None)
  obj.queue_project_id='original-project';obj.queue_timeline_id='original-timeline';obj.batch_id='batch';obj.jobs=[dict(status='待回填')]
  with tempfile.TemporaryDirectory() as d:
   obj.state_path=Path(d)/'queue.json';obj.persist();saved=json.loads(obj.state_path.read_text(encoding='utf-8'))
   self.assertEqual(saved['project_id'],'original-project');self.assertEqual(saved['timeline_id'],'original-timeline')
   del obj.queue_project_id;del obj.queue_timeline_id
   with self.assertRaises(RuntimeError):obj.persist()
   self.assertEqual(json.loads(obj.state_path.read_text(encoding='utf-8')),saved)

if __name__=='__main__':unittest.main()
