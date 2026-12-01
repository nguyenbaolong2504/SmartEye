"""Import the five user-supplied clips without reusing old detection results."""
import hashlib
import shutil
import sys
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from scripts.setup_camera_videos import sample_video
from backend.app.config import DATA
from backend.app.db import SessionLocal,initialize_database
from backend.app.models import Camera,User,VideoJob
from backend.app.camera_video import queue_video,finish_analysis

CLIPS=[
 (1,'15521199_1080_1920_24fps.mp4',[0,.30,1,1],6,180),
 (2,'15521143_1080_1920_24fps.mp4',[0,.38,1,1],6,180),
 (3,'11964619_2160_3840_30fps.mp4',[0,.05,1,1],3,90),
 (4,'15829665_1920_1080_30fps.mp4',[0,.48,1,1],6,120),
 (7,'istockphoto-2246375329-640_adpp_is.mp4',[0,0,1,1],6,120),
]

def input_path(name):
 bundled=ROOT/'database'/'user-videos'/name
 return bundled if bundled.is_file() else Path.home()/'Downloads'/name

def main():
 initialize_database()
 # Validate every input before modifying camera configuration.
 for _,name,_,_,_ in CLIPS:
  if not input_path(name).is_file():raise FileNotFoundError(name)
 with SessionLocal() as db:
  owner=db.find_one(User,{'role':'admin','active':True})
  if not owner:raise ValueError('No active administrator')
  for ident,name,roi,lanes,length in CLIPS:
   camera=db.get(Camera,ident)
   if not camera:raise ValueError(f'Unknown camera {ident}')
   original=input_path(name)
   digest=hashlib.sha256(original.read_bytes()).hexdigest()
   source={'id':f'user-{digest[:16]}','title':name,'author':'Người dùng cung cấp',
    'page_url':'','license':'Nguồn do người dùng cung cấp; chưa xác minh giấy phép','license_url':'',
    'location_note':'Video minh họa do người dùng cung cấp; chưa xác minh địa điểm và giờ quay. Tên camera không phải địa điểm đã xác nhận của clip.',
    'location_verified':False,'is_demo':True,'roi':roi,'capacity':lanes*12,
    'road_profile':{'lanes':lanes,'road_width_m':lanes*3.5,'observed_length_m':length,'usable_fraction':.85,'calibration':'estimated'},
    'calibration_note':'Kích thước đường ước lượng để chạy thử, chưa hiệu chuẩn tốc độ thực.',
    'detector_model':'yolo11s','detect_full_frame':True}
   folder=DATA/'camera-clips';folder.mkdir(parents=True,exist_ok=True)
   cached=folder/f'{source["id"]}.original.mp4'
   if not cached.exists():shutil.copy2(original,cached)
   if original.parent==ROOT/'database'/'user-videos':
    path,encoded_digest=original,digest
   else:
    path,encoded_digest=sample_video(source)
   source['sha256']=encoded_digest
   previous=db.get(VideoJob,camera.analysis_job_id) if camera.analysis_job_id else None
   if previous and previous.status=='completed' and previous.source_metadata.get('sha256')==encoded_digest:
    print(f'Already imported {ident}: {name}',flush=True);continue
   updates={key:source[key] for key in ('roi','capacity','road_profile')}
   db.update(Camera,ident,updates)
   for key,value in updates.items():setattr(camera,key,value)
   job=queue_video(db,camera,owner.id,path,source)
   print(f'Analyzing {ident}: {name} ({job.id})',flush=True)
   finish_analysis(job.id)
   latest=db.get(VideoJob,job.id)
   if not latest or latest.status!='completed':raise RuntimeError(latest.error if latest else 'Missing job')
   print(f'Completed {ident}: {name}',flush=True)

if __name__=='__main__':
 sys.stdout.reconfigure(encoding='utf-8')
 main()
