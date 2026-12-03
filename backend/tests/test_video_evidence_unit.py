import unittest
from backend.app.video_evidence import assess_video

def frames(seconds=10, fps=10, stopped=.9, count=20):
    return [dict(second=i/fps,count=count,occupancy=.4,motion_known=True,
        motion_coverage=.9,stopped_share=stopped,width=960,height=540,camera_shift=[0,0])
        for i in range(seconds*fps)]

class VideoEvidenceTests(unittest.TestCase):
    def test_sustained_queue(self):
        value=assess_video(frames(),10)
        self.assertTrue(value['persistent_queue'])
        self.assertEqual(value['state'],'QUEUED')
    def test_moving_crowd_is_not_queue(self):
        value=assess_video(frames(stopped=.1,count=60),10)
        self.assertEqual(value['state'],'MOVING')
        self.assertFalse(value['persistent_queue'])
    def test_short_clip_and_parked_car(self):
        self.assertFalse(assess_video(frames(seconds=5),5)['persistent_queue'])
        self.assertFalse(assess_video(frames(count=1),10)['persistent_queue'])
    def test_low_coverage_unknown(self):
        data=frames()
        for row in data:row['motion_coverage']=.2
        self.assertEqual(assess_video(data,10)['state'],'UNKNOWN')
    def test_gaps_break_continuity(self):
        data=[r for r in frames() if int(r['second']) not in (3,7)]
        self.assertFalse(assess_video(data,10)['persistent_queue'])
    def test_fps_does_not_change_support(self):
        self.assertEqual(assess_video(frames(fps=2),10)['queue_support'],assess_video(frames(fps=30),10)['queue_support'])
    def test_camera_jump_unknown(self):
        data=frames();data[40]['camera_shift']=[100,100]
        self.assertEqual(assess_video(data,10)['state'],'UNKNOWN')
    def test_invalid_motion_is_not_clear(self):
        data=frames()
        for row in data:row['stopped_share']=float('nan')
        self.assertEqual(assess_video(data,10)['state'],'UNKNOWN')

if __name__=='__main__':unittest.main()
