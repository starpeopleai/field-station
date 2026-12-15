import io,unittest
from itertools import permutations
from PIL import Image
from color_decision import apply
class ColorTests(unittest.TestCase):
 def raw(self,color):
  im=Image.new('RGB',(16,16),color);out=io.BytesIO();im.save(out,format='PNG');return out.getvalue()
 def test_disabled_is_exact_identity_and_does_not_decode(self):
  p={'scores':{'anomalous':.7,'not_anomalous':.3}};self.assertIs(apply(p,b'not-an-image',{}),p)
 def test_vivid_color_can_boost_but_white_cannot(self):
  p={'scores':{'anomalous':.75,'not_anomalous':.25}};policy={'color_decision':{'color_evidence':True}}
  red=apply(p,self.raw('red'),policy);white=apply(p,self.raw('white'),policy)
  self.assertAlmostEqual(red['scores']['anomalous'],.85);self.assertEqual(white['scores'],p['scores']);self.assertEqual(red['color_evidence']['raw_anomaly_score'],.75)
 def test_isolated_color_noise_does_not_boost(self):
  im=Image.new('RGB',(16,16),'black');im.putpixel((8,8),(255,0,0));out=io.BytesIO();im.save(out,format='PNG');p={'scores':{'anomalous':.75,'not_anomalous':.25}}
  self.assertEqual(apply(p,out.getvalue(),{'color_decision':{'color_evidence':True}})['scores'],p['scores'])
 def test_multicolor_bonus_is_bounded(self):
  im=Image.new('RGB',(16,16),'red');im.paste('blue',(0,0,8,16));out=io.BytesIO();im.save(out,format='PNG');p={'scores':{'anomalous':.5,'not_anomalous':.5}}
  result=apply(p,out.getvalue(),{'color_decision':{'color_evidence':True,'color_score_boost':.2,'multicolor_score_boost':.2}})
  self.assertTrue(result['color_evidence']['multicolor']);self.assertAlmostEqual(result['scores']['anomalous'],.7)
 def test_channel_order_and_ties_at_color_thresholds(self):
  # Eight pixels meet the brightness and saturation floors exactly.
  pixels=[*permutations((200,100,150)),(200,100,200),(100,200,100)]
  pixels.extend([(200,101,101),(200,200,200),  # bright but below saturation
                 (255,255,255),(255,254,254),  # at or above the clipping limit
                 (0,0,0),(99,0,0),(0,99,0),(0,0,99)])
  image=Image.new('RGB',(4,4))
  image.putdata(pixels)
  out=io.BytesIO()
  image.save(out,format='PNG')
  rule=dict(color_evidence=True,minimum_color_saturation=.5,minimum_color_fraction=.8,
            color_brightness_floor=200/255,color_clipping_limit=254/255,color_foreground_quantile=0)
  result=apply({'scores':{'anomalous':.7,'not_anomalous':.3}},out.getvalue(),{'color_decision':rule})
  stats=result['color_evidence']
  self.assertEqual((stats['bright_pixels'],stats['colored_pixels'],stats['colored_fraction']),(10,8,.8))
  self.assertTrue(stats['qualified'])
  self.assertTrue(stats['multicolor'])
  self.assertEqual(result['scores']['anomalous'],.85)
