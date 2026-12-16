import tempfile,threading,unittest,weakref
from pathlib import Path
from unittest.mock import patch
import cv2,numpy as np
from recognition_preview import RecognitionPreview,unpack
class PreviewTests(unittest.TestCase):
 def test_copy_only_for_annotations_and_keep_tag_order(self):
  root=Path(self.enterContext(tempfile.TemporaryDirectory()))
  image=np.frombuffer(bytes(180*320*3),np.uint8).reshape(180,320,3)
  objects=[dict(suggested_label=label,box=[100+i*400,400,120,120],proposed_track_id=str(i))
           for i,label in enumerate(('unknown','anomalous','bird','anomalous'))]
  timing=dict(sequence=123,pts_seconds=2.05,received_epoch=100)
  for selected,tracks in (([],[]),(objects[::2],[]),(objects,['1','3'])):
   with self.subTest(count=len(selected)):
    with patch.object(cv2,'imencode',wraps=cv2.imencode) as encode:
     worker=RecognitionPreview(root)
     worker.submit(image,selected,timing,'run','model')
     worker.close()
    self.assertIsNone(worker.error)
    encode.assert_called_once()
    rendered=encode.call_args.args[1]
    meta,jpeg=unpack((root/'preview.bin').read_bytes())
    self.assertEqual([tag['proposed_track_id'] for tag in meta['tags']],tracks)
    self.assertEqual((meta['sequence'],meta['pts_seconds'],meta['source_received_epoch']),(123,2.05,100))
    if tracks:
     self.assertFalse(np.shares_memory(rendered,image))
     for left in (80,210):
      self.assertTrue(rendered[65:90,left:left+35].any())
    else:
     self.assertIs(rendered,image)
    self.assertEqual(jpeg,cv2.imencode('.jpg',rendered,[cv2.IMWRITE_JPEG_QUALITY,85])[1].tobytes())

 def test_idle_worker_releases_last_input_even_after_render_error(self):
  root=Path(self.enterContext(tempfile.TemporaryDirectory()))
  worker=RecognitionPreview(root)
  idle=threading.Event()
  wait=worker.condition.wait
  def signal_idle():
   idle.set()
   wait()
  with worker.condition:
   self.enterContext(patch.object(worker.condition,'wait',signal_idle))
  self.addCleanup(worker.close)
  # A missing box must report an error, then the next preview must recover.
  for seq,objects in enumerate(([dict(suggested_label='anomalous')],[])):
   with self.subTest(sequence=seq):
    image=np.zeros((90,160,3),np.uint8)
    ref=weakref.ref(image)
    with worker.condition:
     idle.clear()
     worker.submit(image,objects,dict(sequence=seq,pts_seconds=seq/60,received_epoch=100),'run','model')
     del image
    self.assertTrue(idle.wait(5))
    self.assertEqual(worker.rendered,seq)
    self.assertEqual(worker.error is None,seq==1)
    self.assertIsNone(ref())

 def test_same_frame_tags_and_pixels_are_one_atomic_derivative(self):
  with tempfile.TemporaryDirectory() as tmp:
   root=Path(tmp);image=np.zeros((720,1280,3),np.uint8);worker=RecognitionPreview(root);timing={'sequence':123,'pts_seconds':2.05,'received_epoch':100};objects=[{'suggested_label':'anomalous','box':[100,100,40,40],'proposed_track_id':'bird-1'},{'suggested_label':'cloud','box':[400,100,40,40],'proposed_track_id':'cloud-1'}]
   worker.submit(image,objects,timing,'run-test','model-test');worker.close();meta,jpeg=unpack((root/'preview.bin').read_bytes())
   self.assertEqual(meta['sequence'],123);self.assertEqual(meta['source_received_epoch'],100);self.assertEqual([o['label'] for o in meta['tags']],['anomalous']);self.assertTrue(meta['derivative']);self.assertFalse(meta['capture_control']);self.assertEqual(cv2.imdecode(np.frombuffer(jpeg,np.uint8),1).shape,image.shape);self.assertEqual(np.count_nonzero(image),0)
 def test_incomplete_bundle_is_rejected(self):
  for raw in (b'',b'\x00\x00\x00\x40broken'):
   with self.assertRaises(ValueError):unpack(raw)

 def test_non_anomalous_detections_leave_live_pixels_unboxed(self):
  with tempfile.TemporaryDirectory() as tmp:
   root=Path(tmp);image=np.zeros((720,1280,3),np.uint8);worker=RecognitionPreview(root)
   objects=[dict(suggested_label=label,box=[100+i*100,100,40,40],proposed_track_id=str(i)) for i,label in enumerate(('not_anomalous','unknown','bird','cloud'))]
   worker.submit(image,objects,dict(sequence=1,pts_seconds=1,received_epoch=100),'run','model');worker.close()
   meta,jpeg=unpack((root/'preview.bin').read_bytes())
   self.assertEqual(meta['tags'],[]);self.assertEqual(np.count_nonzero(cv2.imdecode(np.frombuffer(jpeg,np.uint8),1)),0)
   self.assertEqual(len(objects),4)
