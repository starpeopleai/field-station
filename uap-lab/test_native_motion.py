import unittest
from unittest.mock import patch
import cv2,numpy as np
from native_motion import NativeMotion
class MotionTests(unittest.TestCase):
 def test_single_frame_target_is_preserved_as_candidate(self):
  d=NativeMotion();base=np.full((120,160),100,np.uint8);d.update(base,0)
  frame=base.copy();cv2.rectangle(frame,(60,40),(68,48),30,-1)
  boxes,status=d.update(frame,1/60);self.assertTrue(any(x<=64<=x+w and y<=44<=y+h for x,y,w,h in boxes));self.assertFalse(status['warming'])
 def test_smooth_moving_cloud_gradient_is_not_compact_target(self):
  d=NativeMotion();base=np.tile(np.linspace(50,150,160,dtype=np.uint8),(120,1))
  for i in range(20):
   boxes,_=d.update(np.clip(base.astype(int)+i,0,255).astype(np.uint8),i/60);self.assertEqual(boxes,[])
 def test_motion_blurred_silhouette_remains_a_candidate(self):
  base=np.full((1080,1920),160,np.uint8)
  for blur in (0,1,2,3,4):
   with self.subTest(blur=blur):
    detector=NativeMotion();detector.update(base,0)
    frame=base.copy();cv2.ellipse(frame,(800,400),(25,10),20,0,360,60,-1)
    if blur:frame=cv2.GaussianBlur(frame,(0,0),blur)
    boxes,_=detector.update(frame,1/60)
    self.assertTrue(any(x<825 and x+w>775 and y<415 and y+h>385 for x,y,w,h in boxes))
 def test_broad_moving_cloud_has_no_compact_candidates(self):
  yy,xx=np.mgrid[:360,:640]
  detector=NativeMotion()
  for i in range(30):
   cloud=120+60*np.exp(-((xx-240-i*2)**2+(yy-180)**2)/(2*65**2))
   boxes,_=detector.update(cloud.astype(np.uint8),i/60)
   self.assertEqual(boxes,[])
 def test_close_large_silhouette_is_not_discarded_by_size(self):
  base=np.full((1080,1920),160,np.uint8)
  detector=NativeMotion();detector.update(base,0)
  frame=base.copy();cv2.ellipse(frame,(800,400),(230,110),20,0,360,60,-1)
  frame=cv2.GaussianBlur(frame,(0,0),2)
  boxes,_=detector.update(frame,1/60)
  self.assertTrue(any(w>1920*.15 or h>1080*.15 for x,y,w,h in boxes))
 def test_uniform_exposure_change_does_not_create_objects(self):
  detector=NativeMotion()
  for i in range(30):
   boxes,_=detector.update(np.full((360,640),80+i*3,np.uint8),i/60)
   self.assertEqual(boxes,[])
 def test_full_frame_difference_and_erosion_reuse_temporary_pixels(self):
  detector=NativeMotion()
  base=np.full((120,160),100,np.uint8)
  detector.update(base,0)
  frame=base.copy()
  frame[10:18,20:28]=33
  frame[80:88,100:108]=200
  frame.flags.writeable=False
  with patch.object(cv2,'absdiff',wraps=cv2.absdiff) as diff, patch.object(cv2,'erode',wraps=cv2.erode) as erode:
   boxes,status=detector.update(frame,.02)
  self.assertEqual(boxes,[[20,10,10,10],[100,80,10,10]])
  self.assertEqual(status,dict(warming=False,global_change=False,candidate_count=2))
  # The first calls process the whole frame, before local detail filtering.
  scratch=diff.call_args_list[0].args[1]
  self.assertIs(diff.call_args_list[0].kwargs.get('dst'),scratch)
  self.assertIs(erode.call_args_list[0].kwargs.get('dst'),scratch)
  expected=base.astype(np.float32)
  cv2.accumulateWeighted(frame,expected,.04)
  np.testing.assert_array_equal(detector.background,expected)
  self.assertEqual(detector.last_pts,.02)

 def test_single_dilation_matches_both_passes_at_edges_and_in_crops(self):
  base=np.full((181,321),100,np.uint8)
  dilate=cv2.dilate
  for y,x in [(0,0),(37,53)]:
   with self.subTest(origin=(y,x)):
    frame=base.copy()
    frame[y:y+8,x:x+8]=33
    frame[y+1:y+9,x+11:x+19]=33
    frame[-8:,-8:]=33
    frame.flags.writeable=False
    detector=NativeMotion()
    detector.update(base,0)
    with patch.object(cv2,'dilate',wraps=cv2.dilate) as expand, \
         patch.object(cv2,'connectedComponentsWithStats',wraps=cv2.connectedComponentsWithStats) as label:
     detector.update(frame,.02)
    expand.assert_called_once()
    label.assert_called_once()
    opened=dilate(expand.call_args.args[0],np.ones((2,2),np.uint8))
    expected=dilate(opened,np.ones((3,3),np.uint8))
    np.testing.assert_array_equal(label.call_args.args[0],expected)

 def test_quiet_native_frame_advances_state_without_building_a_mask(self):
  base=np.full((545,965),100,np.uint8)
  detector=NativeMotion()
  detector.update(base,0)
  frame=base+7
  with patch.object(cv2,'compare',wraps=cv2.compare) as compare:
   self.assertEqual(detector.update(frame,.06),([],dict(warming=False,global_change=False,candidate_count=0)))
   compare.assert_not_called()
  expected=base.astype(np.float32)
  cv2.accumulateWeighted(frame,expected,.04)
  np.testing.assert_array_equal(detector.background,expected)
  self.assertEqual(detector.last_pts,.06)

 def test_mask_trims_quiet_rows_without_changing_native_order(self):
  base=np.full((545,965),100,np.uint8)
  # The first band ends at row 68. The next band has an odd origin,
  # so shifting by one row can reverse the order of these two targets.
  for y in (69,70,536):
   with self.subTest(y=y):
    frame=base+7
    frame[y:y+8,200:208]=92
    frame[y+1:y+9,100:108]=92
    frame.flags.writeable=False
    local,full=NativeMotion(),NativeMotion()
    for detector in (local,full):detector.update(base,0)
    with patch('native_motion._MIN_SPLIT_SAVINGS',frame.size+1):
     expected=full.update(frame,.06)
    self.assertEqual(len(expected[0]),2)
    with patch.object(cv2,'compare',wraps=cv2.compare) as compare:
     self.assertEqual(local.update(frame,.06),expected)
    self.assertLess(compare.call_args_list[0].args[0].size,frame.size//2)
    np.testing.assert_array_equal(local.background,full.background)
    self.assertEqual(local.last_pts,.06)

 def test_cropped_exposure_uses_full_frame_area(self):
  base=np.full((545,965),100,np.uint8)
  for extra in (15,16):
   with self.subTest(extra=extra):
    frame=base.copy()
    frame[200:309]=116  # Exactly one fifth of the full frame.
    frame[309,0]+=extra
    detector=NativeMotion()
    detector.update(base,0)
    _,status=detector.update(frame,.06)
    self.assertEqual(status['global_change'],extra==16)

 def test_local_erosion_preserves_real_and_artificial_row_boundaries(self):
  base=np.full((544,961),100,np.uint8)
  # At a real top edge a one-row stripe survives erosion. At the start
  # of a cropped band (204) it must see the unchanged row above it.
  for y in (0,203,204,205,535):
   with self.subTest(y=y):
    frame=base+7
    frame[y,10:20]=33
    frame[y:y+8,900:908]=33
    frame[y+1:y+9,400:408]=33
    frame.flags.writeable=False
    local,full=NativeMotion(),NativeMotion()
    for detector in (local,full):detector.update(base,0)
    with patch('native_motion._MIN_SPLIT_SAVINGS',frame.size+1):
     expected=full.update(frame,.06)
    self.assertEqual(len(expected[0]),3 if y==0 else 2)
    with patch.object(cv2,'erode',wraps=cv2.erode) as erode:
     self.assertEqual(local.update(frame,.06),expected)
    self.assertEqual(local.last_pts,.06)
    np.testing.assert_array_equal(local.background,full.background)
    self.assertLess(erode.call_args_list[0].args[0].size,frame.size//2)

 def test_exposure_edges_reuse_blur_buffers_and_preserve_clipped_targets(self):
  base=np.full((181,321),100,np.uint8)
  frame=np.full_like(base,120)
  frame[:10,:10]=33
  frame[-10:,-10:]=33
  frame.flags.writeable=False
  detector=NativeMotion()
  detector.update(base,0)
  blur=cv2.GaussianBlur
  buffers=[]
  def record_blur(*args,**kwargs):
   result=blur(*args,**kwargs)
   buffers.append(result)
   return result
  with patch.object(cv2,'GaussianBlur',record_blur), patch.object(cv2,'erode',wraps=cv2.erode) as erode:
   boxes,status=detector.update(frame,.02)
  self.assertEqual(boxes,[[0,0,17,17],[306,166,15,15]])
  self.assertEqual(status,dict(warming=False,global_change=True,candidate_count=2))
  self.assertEqual(detector.last_pts,.02)
  expected=base.astype(np.float32)
  cv2.accumulateWeighted(frame,expected,.04)
  np.testing.assert_array_equal(detector.background,expected)
  # The detail erosion can use the two blur arrays for both input and output.
  self.assertEqual(len(buffers),2)
  edges=erode.call_args
  self.assertIs(edges.args[0],buffers[0])
  self.assertIs(edges.kwargs.get('dst'),buffers[1])

 def test_subthreshold_frame_skips_erosion_but_advances_background_and_time(self):
  detector=NativeMotion()
  base=np.full((32,48),100,np.uint8)
  detector.update(base,0)
  frame=base+7
  with patch.object(cv2,'erode',wraps=cv2.erode) as erode:
   self.assertEqual(detector.update(frame,.06),([],dict(warming=False,global_change=False,candidate_count=0)))
   erode.assert_not_called()
  expected=base.astype(np.float32)
  cv2.accumulateWeighted(frame,expected,.04)
  np.testing.assert_array_equal(detector.background,expected)
  self.assertEqual(detector.last_pts,.06)

 def test_global_change_requires_more_than_one_fifth_above_15_before_erosion(self):
  base=np.full((20,20),100,np.uint8)
  # All changed pixels are isolated. Exactly 80 of 400 are above 15,
  # and one more can cross either threshold without surviving erosion.
  for extra in (7,8,15,16):
   with self.subTest(extra=extra):
    detector=NativeMotion()
    detector.update(base,0)
    frame=base.copy()
    frame[1:16:2,1::2]=116
    frame[17,1]+=extra
    self.assertEqual(detector.update(frame,.02),
                     ([],dict(warming=False,global_change=extra==16,candidate_count=0)))

 def test_isolated_changes_skip_blurs_but_keep_exposure_and_state(self):
  detector=NativeMotion()
  base=np.full((32,48),100,np.uint8)
  detector.update(base,0)
  frame=base.copy()
  frame[1::2,1::2]=116  # Over 20% changed, but no 2x2 block survives.
  with patch.object(cv2,'GaussianBlur',wraps=cv2.GaussianBlur) as blur:
   self.assertEqual(detector.update(frame,.06),([],dict(warming=False,global_change=True,candidate_count=0)))
   blur.assert_not_called()
  expected=base.astype(np.float32)
  cv2.accumulateWeighted(frame,expected,.04)
  np.testing.assert_array_equal(detector.background,expected)
  self.assertEqual(detector.last_pts,.06)

 def test_change_threshold_and_opening_at_image_borders(self):
  detector=NativeMotion()
  frame=np.full((40,60),100,np.uint8)
  detector.update(frame,0)
  # OpenCV's default erosion border lets the top-left pixel survive alone.
  frame[0,0]=108
  frame[10:12,23:25]=108
  frame[20:22,40:42]=107
  frame[-3:-1,-3:-1]=108
  boxes,status=detector.update(frame,1/60)
  self.assertEqual(boxes,[[0,0,3,3],[23,10,4,4],[57,37,3,3]])
  self.assertEqual(status,dict(warming=False,global_change=False,candidate_count=3))

 def test_local_blurs_include_outermost_pixel_needed_by_erosion(self):
  frame=np.full((40,80),100,np.uint8)
  # The only surviving change is at (21,21). The stripe eight pixels
  # away raises soft detail at x=20 from 4 to the threshold of 5.
  frame[:,13]=255
  frame[20:22,20]=96
  frame[20:22,21]=94
  base=frame.copy()
  base[20:22,20:22]+=8
  detector=NativeMotion()
  detector.update(base,0)
  with patch.object(cv2,'GaussianBlur',wraps=cv2.GaussianBlur) as blur:
   boxes,status=detector.update(frame,1/60)
   self.assertEqual([call.args[0].shape for call in blur.call_args_list],[(17,17),(17,17)])
  self.assertEqual(boxes,[[20,20,4,4]])
  self.assertEqual(status,dict(warming=False,global_change=False,candidate_count=1))

 def test_local_motion_matches_full_frame_at_clipped_edges(self):
  base=np.random.default_rng(42).integers(96,105,(73,101),dtype=np.uint8)
  local,full=NativeMotion(),NativeMotion()
  for detector in (local,full):
   detector.update(base,0)
  for i,(y,x) in enumerate([(0,0),(1,83),(60,84),(60,0),(30,37)],1):
   frame=base.copy()
   frame[y:y+4,x:x+5]=70
   frame[y+7:y+13,x+10:x+17]=130
   pts=i*1001/60000
   with patch.object(cv2,'boundingRect',return_value=(0,0,101,73)):
    expected=full.update(frame,pts)
   self.assertEqual(local.update(frame,pts),expected)
   self.assertEqual(local.last_pts,pts)
   np.testing.assert_array_equal(local.background,full.background)

 def test_single_component_uses_local_mask_and_native_coordinates(self):
  base=np.full((481,641),100,np.uint8)
  for y,x in [(0,0),(0,630),(473,0),(473,630),(220,305)]:
   with self.subTest(y=y,x=x):
    frame=base.copy()
    frame[y:y+8,x:x+11]=33
    detector=NativeMotion()
    detector.update(base,0)
    with patch.object(cv2,'connectedComponentsWithStats',wraps=cv2.connectedComponentsWithStats) as label:
     boxes,status=detector.update(frame,.02)
     label.assert_called_once()
     self.assertLess(label.call_args.args[0].size,base.size)
    self.assertEqual(boxes,[[x,y,min(13,641-x),min(10,481-y)]])
    self.assertEqual(status,dict(warming=False,global_change=False,candidate_count=1))

 def test_multiple_components_keep_full_frame_order(self):
  base=np.full((481,641),100,np.uint8)
  # A crop can change the row parity and reverse OpenCV's label order
  # when the right-hand object starts one scan line above the left.
  for y,x in [(220,335),(221,335),(10,600)]:
   with self.subTest(y=y,x=x):
    frame=base.copy()
    frame[y:y+8,x:x+11]=33
    other_y=y+1 if x==335 else 400
    frame[other_y:other_y+8,305:316]=33
    local,full=NativeMotion(),NativeMotion()
    for detector in (local,full):detector.update(base,0)
    with patch.object(cv2,'boundingRect',return_value=(0,0,641,481)):
     expected=full.update(frame,.02)
    self.assertEqual(len(expected[0]),2)
    self.assertEqual(local.update(frame,.02),expected)

 def test_nearby_components_use_one_local_label_pass_in_native_order(self):
  base=np.full((481,641),100,np.uint8)
  # Vary both crop origins by one pixel. The two leading objects start
  # on consecutive rows, so their label order depends on row alignment.
  for y in (120,121):
   for x in (200,201):
    with self.subTest(y=y,x=x):
     frame=base.copy()
     frame[y:y+8,x+40:x+48]=30
     frame[y+1:y+9,x:x+8]=30
     frame[y+24:y+32,x+16:x+24]=30
     local,full=NativeMotion(),NativeMotion()
     for detector in (local,full):detector.update(base,0)
     with patch.object(cv2,'boundingRect',return_value=(0,0,641,481)):
      expected=full.update(frame,.02)
     self.assertEqual(len(expected[0]),3)
     with patch.object(cv2,'connectedComponentsWithStats',wraps=cv2.connectedComponentsWithStats) as label:
      self.assertEqual(local.update(frame,.02),expected)
      label.assert_called_once()
      self.assertLess(label.call_args.args[0].size,base.size//16)

 def test_distant_targets_skip_blurring_empty_space_in_both_orientations(self):
  # The first box needs the stripe eight pixels from the surviving change.
  # The last box is clipped by the frame boundary.
  frame=np.full((541,961),100,np.uint8)
  frame[:,93]=255
  frame[100:102,100:102]=[96,94]
  base=frame.copy()
  base[100:102,100:102]+=8
  frame[182:187,201:206]=230
  frame[-8:,-11:]=33
  expected=[[100,100,4,4],[201,182,7,7],[950,533,11,8]]
  for transpose in (False,True):
   with self.subTest(transpose=transpose):
    if transpose:
     base,frame=base.T.copy(),frame.T.copy()
     expected=[[y,x,h,w] for x,y,w,h in expected]
    detector=NativeMotion()
    detector.update(base,0)
    with patch.object(cv2,'GaussianBlur',wraps=cv2.GaussianBlur) as blur:
     boxes,status=detector.update(frame,.06)
    self.assertEqual(boxes,expected)
    self.assertEqual(status,dict(warming=False,global_change=False,candidate_count=3))
    self.assertLess(sum(call.args[0].size for call in blur.call_args_list),base.size)

 def test_spread_targets_limit_detail_blurs_inside_both_halves(self):
  base=np.full((1080,1920),100,np.uint8)
  # This patch disappears into a flat field and must be filtered out.
  base[70:90,1800:1820]=80
  # Each half spans most rows. The lower targets can share a native
  # label block row even though the right one starts a pixel earlier.
  for y in (900,901):
   with self.subTest(y=y):
    frame=np.full_like(base,100)
    for x,top in [(0,0),(500,y+1),(1400,y),(1912,100)]:
     frame[top:top+8,x:x+8]=33
    frame.flags.writeable=False
    local,full=NativeMotion(),NativeMotion()
    for detector in (local,full):detector.update(base,0)
    with patch('native_motion._MIN_SPLIT_SAVINGS',frame.size+1):
     expected=full.update(frame,.06)
    self.assertEqual(len(expected[0]),4)
    with patch.object(cv2,'GaussianBlur',wraps=cv2.GaussianBlur) as blur:
     self.assertEqual(local.update(frame,.06),expected)
    self.assertLess(sum(call.args[0].size for call in blur.call_args_list),frame.size//16)
    np.testing.assert_array_equal(local.background,full.background)
    self.assertEqual(local.last_pts,.06)

 def test_separate_label_passes_keep_top_to_bottom_order_and_clipped_boxes(self):
  base=np.full((541,961),100,np.uint8)
  frame=base.copy()
  # The horizontal split finds the lower group first. The upper group
  # starts on adjacent scan lines, where the native block grid matters.
  frame[100:108,901:909]=33
  frame[101:109,860:868]=33
  frame[-8:,:11]=33
  for image in (frame,frame.T.copy()):
   with self.subTest(shape=image.shape):
    local,full=NativeMotion(),NativeMotion()
    for detector in (local,full):detector.update(np.full_like(image,100),0)
    with patch('native_motion._detail_regions',side_effect=lambda changed,region:(region,)):
     expected=full.update(image,.06)
    self.assertEqual(len(expected[0]),3)
    with patch.object(cv2,'connectedComponentsWithStats',wraps=cv2.connectedComponentsWithStats) as label:
     self.assertEqual(local.update(image,.06),expected)
     self.assertLess(sum(call.args[0].size for call in label.call_args_list),image.size//16)
    self.assertEqual(local.last_pts,.06)
    np.testing.assert_array_equal(local.background,full.background)

 def test_interleaved_rows_keep_native_label_order_across_horizontal_split(self):
  base=np.full((541,961),100,np.uint8)
  frame=base.copy()
  for y,x in [(10,10),(270,900),(500,10)]:frame[y:y+8,x:x+8]=33
  detector=NativeMotion()
  detector.update(base,0)
  boxes,_=detector.update(frame,.02)
  self.assertEqual(boxes,[[10,10,10,10],[900,270,10,10],[10,500,10,10]])

 def test_interleaved_groups_skip_empty_columns_in_one_label_pass(self):
  base=np.full((541,961),100,np.uint8)
  # Vary the gap parity. The right-hand target starts one row above
  # a left-hand one, and the final box touches both image boundaries.
  for x in (860,861):
   with self.subTest(x=x):
    frame=base.copy()
    for y,left in [(10,11),(200,x),(201,33),(340,21),(533,953)]:
     frame[y:y+8,left:left+8]=33
    local,full=NativeMotion(),NativeMotion()
    for detector in (local,full):detector.update(base,0)
    with patch('native_motion._detail_regions',side_effect=lambda changed,region:(region,)):
     expected=full.update(frame,.06)
    self.assertEqual(len(expected[0]),5)
    with patch.object(cv2,'connectedComponentsWithStats',wraps=cv2.connectedComponentsWithStats) as label:
     self.assertEqual(local.update(frame,.06),expected)
     label.assert_called_once()
     self.assertLess(label.call_args.args[0].size,frame.size//4)
    self.assertEqual(local.last_pts,.06)
    np.testing.assert_array_equal(local.background,full.background)

 def test_sparse_targets_do_not_rescan_empty_columns_after_filtering(self):
  base=np.random.default_rng(731).integers(157,164,(1080,1920),dtype=np.uint8)
  local,full=NativeMotion(),NativeMotion()
  for detector in (local,full):detector.update(base,0)
  for i in range(2):
   frame=base.copy()
   for x,y in ((20,20),(20,1000),(1820,500)):
    cv2.circle(frame,(x+i,y+i),12,50,-1)
   pts=(i+1)*1001/60000
   with patch('native_motion._MIN_SPLIT_SAVINGS',frame.size+1):
    expected=full.update(frame,pts)
   self.assertEqual(len(expected[0]),3)
   with patch.object(cv2,'boundingRect',wraps=cv2.boundingRect) as scan:
    self.assertEqual(local.update(frame,pts),expected)
   # Only the initial motion bounds need more than half the frame.
   self.assertLessEqual(sum(call.args[0].size>frame.size//2 for call in scan.call_args_list),1)
   self.assertEqual(local.last_pts,pts)
   np.testing.assert_array_equal(local.background,full.background)

 def test_target_crossing_long_axis_split_still_allows_perpendicular_gap(self):
  base=np.full((541,961),100,np.uint8)
  frame=base.copy()
  # The middle target straddles the horizontal midpoint. Keep adjacent
  # scan lines in native block order and clip the bottom-right target.
  for y,x in [(11,0),(10,476),(500,120),(533,953)]:
   frame[y:y+8,x:x+8]=33
  for image in (frame,frame.T.copy()):
   with self.subTest(shape=image.shape):
    local,full=NativeMotion(),NativeMotion()
    for detector in (local,full):detector.update(np.full_like(image,100),0)
    with patch('native_motion._MIN_SPLIT_SAVINGS',image.size+1):
     expected=full.update(image,.06)
    self.assertEqual(len(expected[0]),4)
    with patch.object(cv2,'GaussianBlur',wraps=cv2.GaussianBlur) as blur:
     self.assertEqual(local.update(image,.06),expected)
    self.assertLess(sum(call.args[0].size for call in blur.call_args_list),image.size//2)
    self.assertEqual(local.last_pts,.06)
    np.testing.assert_array_equal(local.background,full.background)

 def test_large_region_with_both_midpoints_occupied_uses_clear_row_gap(self):
  base=np.full((1080,1920),100,np.uint8)
  for block_upper_gap in (False,True):
   with self.subTest(block_upper_gap=block_upper_gap):
    frame=base.copy()
    # The center target crosses both midlines. Include adjacent scan
    # lines in the upper group and a clipped target at the far corner.
    targets=[(0,11),(40,10),(956,536),(1912,1072)]
    if block_upper_gap:targets.append((320,268))
    for x,y in targets:frame[y:y+8,x:x+8]=33
    frame.flags.writeable=False
    local,full=NativeMotion(),NativeMotion()
    for detector in (local,full):detector.update(base,0)
    with patch('native_motion._MIN_SPLIT_SAVINGS',frame.size+1):
     expected=full.update(frame,.06)
    self.assertEqual(len(expected[0]),len(targets))
    with patch.object(cv2,'GaussianBlur',wraps=cv2.GaussianBlur) as blur, \
         patch.object(cv2,'connectedComponentsWithStats',wraps=cv2.connectedComponentsWithStats) as label:
     self.assertEqual(local.update(frame,.06),expected)
    self.assertEqual(local.last_pts,.06)
    np.testing.assert_array_equal(local.background,full.background)
    self.assertLess(sum(call.args[0].size for call in blur.call_args_list),frame.size//2)
    self.assertLess(sum(call.args[0].size for call in label.call_args_list),frame.size//2)

 def test_split_bands_crop_sparse_detail_before_labeling(self):
  base=np.full((1080,1920),120,np.uint8)
  for delta,targets,limit in [(20,(),230400),
                              (12,((450,440),(450,640)),12450),
                              (12,((20,440),(1900,440)),100000),
                              (12,((20,640),(1900,640)),100000)]:
   # Transposing puts both bands in one label pass. The last two crops
   # are tall enough for compaction but lie on just one side of the gap.
   for transpose in (False,True):
    with self.subTest(delta=delta,targets=targets,transpose=transpose):
     initial=base.T.copy() if transpose else base
     local,full=NativeMotion(),NativeMotion()
     for detector in (local,full):detector.update(initial,0)
     for i,change in enumerate((-delta,delta)):
      frame=base.copy()
      frame[:490]=frame[-490:]=120+change
      for x,y in targets:cv2.circle(frame,(x+3*i,y),12,50,-1)
      if transpose:frame=frame.T.copy()
      pts=(i+1)*1001/60000
      with patch('native_motion._MIN_SPLIT_SAVINGS',frame.size+1):
       expected=full.update(frame,pts)
      self.assertEqual(len(expected[0]),2)
      self.assertEqual(expected[1]['global_change'],delta==20)
      with patch.object(cv2,'connectedComponentsWithStats',wraps=cv2.connectedComponentsWithStats) as label:
       self.assertEqual(local.update(frame,pts),expected)
      self.assertLessEqual(sum(call.args[0].size for call in label.call_args_list),limit)
      self.assertEqual(local.last_pts,pts)
      np.testing.assert_array_equal(local.background,full.background)

 def test_object_crossing_split_keeps_one_box(self):
  base=np.full((541,961),100,np.uint8)
  frame=base.copy()
  frame[:8,:11]=33
  frame[270:280,472:488]=33
  frame[-8:,-11:]=33
  detector=NativeMotion()
  detector.update(base,0)
  with patch.object(cv2,'GaussianBlur',wraps=cv2.GaussianBlur) as blur:
   boxes,status=detector.update(frame,.06)
   self.assertEqual(blur.call_count,2)
  self.assertEqual(boxes,[[0,0,13,10],[472,270,18,12],[950,533,11,8]])
  self.assertEqual(status['candidate_count'],3)

 def test_broad_change_labels_only_remaining_detail_in_native_order(self):
  # The right target starts one row earlier. Shifting the pair by one
  # row changes their native 2x2 block order. Also exercise frame clipping.
  for y,x,expected in [
   (120,201,[[197,117,18,18],[237,116,18,18]]),
   (121,200,[[236,117,18,18],[196,118,18,18]]),
   (0,0,[[0,0,15,16],[35,0,20,14]]),
   (532,913,[[948,527,13,14],[908,529,20,12]])]:
   with self.subTest(y=y,x=x):
    frame=np.full((541,961),120,np.uint8)
    base=frame.copy()
    if y in (120,121):
     base[33:521,41:921]=100  # Nonzero origin for the initial change region.
    else:
     base[:]=100
    frame[y:y+8,x+40:x+48]=33
    frame[y+1:y+9,x:x+8]=33
    detector=NativeMotion()
    detector.update(base,0)
    with patch.object(cv2,'connectedComponentsWithStats',wraps=cv2.connectedComponentsWithStats) as label:
     boxes,status=detector.update(frame,.06)
    self.assertEqual(boxes,expected)
    self.assertEqual(status,dict(warming=False,global_change=True,candidate_count=2))
    self.assertEqual(detector.last_pts,.06)
    background=base.astype(np.float32)
    cv2.accumulateWeighted(frame,background,.04)
    np.testing.assert_array_equal(detector.background,background)
    label.assert_called_once()
    self.assertLess(label.call_args.args[0].size,frame.size//16)

 def test_dense_exposure_aligns_label_width_before_checking_savings(self):
  # Keep the original bounds for a five-column saving. Round 1795 and
  # 1797 outwards. Rounding 1799 to 1800 saves only 121 * 1080 pixels.
  for width,start,stop,value,count,expected_width in [
   (1920,0,1920,50,672,1920),
   (1920,2,1772,25,630,1796),
   (1920,4,1774,25,630,1798),
   (1921,6,1776,25,630,1921)]:
   with self.subTest(width=width,start=start):
    base=np.random.default_rng(731).integers(157,164,(1080,width),dtype=np.uint8)
    frame=base-20
    cv2.circle(frame,(450,330),12,50,-1)
    for y in range(0,1080,53):
     for x in range(start,stop,61):
      frame[y:y+10,x:x+10]=value
    detector,full=NativeMotion(),NativeMotion()
    for model in (detector,full):model.update(base,0)
    with patch('native_motion._MIN_SPLIT_SAVINGS',frame.size+1):
     expected=full.update(frame,1001/60000)
    with patch.object(cv2,'connectedComponentsWithStats',wraps=cv2.connectedComponentsWithStats) as label:
     boxes,status=detector.update(frame,1001/60000)
    self.assertEqual((boxes,status),expected)
    self.assertEqual(len(boxes),count)
    self.assertEqual(status,dict(warming=False,global_change=True,candidate_count=count))
    label.assert_called_once()
    self.assertEqual(label.call_args.args[0].shape,(1080,expected_width))

 def test_empty_mask_keeps_exposure_trigger_and_advances_background(self):
  detector=NativeMotion()
  base=np.full((32,48),100,np.uint8)
  detector.update(base,0)
  exposure=np.full_like(base,116)
  with patch.object(cv2,'connectedComponentsWithStats',wraps=cv2.connectedComponentsWithStats) as label:
   self.assertEqual(detector.update(exposure,.06),([],dict(warming=False,global_change=True,candidate_count=0)))
   label.assert_not_called()
  expected=base.astype(np.float32)
  cv2.accumulateWeighted(exposure,expected,.04)
  np.testing.assert_array_equal(detector.background,expected)
  self.assertEqual(detector.last_pts,.06)
  # Without the empty frame's timestamp, the 120 ms gap would reset detection.
  frame=np.full_like(base,101)
  frame[4:6,3:5]=240
  frame[-4:-2,-4:-2]=240
  boxes,status=detector.update(frame,.12)
  self.assertEqual(boxes,[[3,4,4,4],[44,28,4,4]])
  self.assertEqual(status,dict(warming=False,global_change=False,candidate_count=2))
 def test_timestamp_gap_resets_background(self):
  d=NativeMotion();base=np.zeros((120,160),np.uint8);d.update(base,0);_,status=d.update(base,1);self.assertTrue(status['warming'])
