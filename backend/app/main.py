import csv
import asyncio
import hashlib
import io
import logging
import os
import re
import threading
import time
import uuid
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse
from typing import Literal
from fastapi import FastAPI, BackgroundTasks, Depends, HTTPException, Request, Response, UploadFile, File, Form
from fastapi.responses import FileResponse, StreamingResponse, JSONResponse
from fastapi.exceptions import RequestValidationError
from pymongo.errors import DuplicateKeyError, PyMongoError
from . import schemas as S
from .config import COOKIE_SECURE, PRODUCTION, UPLOADS, MAX_UPLOAD, MODEL_PATH, TTL_MINUTES
from .db import initialize_database, get_database, get_db, SessionLocal, stamp, now
from .models import User, LoginSession, ResetToken, PasswordOTP, Segment, Camera, Observation, VideoJob, Favorite, AlertRule, Notification, Audit
from .security import optional_user, require_user, traffic_member, can, permit, admin, hash_password, verify_password, token_hash, create_session, public_user, audit
from .business_common import allowed_query, check_segment_scope, require_global_scope
from .seed import seed, PLACES
from .traffic import classify, latest_observations, observation_dict, emit_alerts
from .routing import search_routes
from .demo_data import router as demo_router, start_demo, status as demo_status, enabled as demo_enabled, current_states
from .map_services import router as map_router, settings as map_settings

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger('smarteye')

def submit(ident):
    """Import optional legacy inference dependencies only when explicitly enabled."""
    from .video import submit as legacy_submit
    return legacy_submit(ident)

@asynccontextmanager
async def lifespan(app):
    try:
        initialize_database()
    except PyMongoError:
        raise RuntimeError('Không kết nối được MongoDB. Chạy MongoDB Server/Docker và kiểm tra MONGODB_URI, MONGODB_DB trong .env.') from None
    with SessionLocal() as db:
        db.database.forecast_runs.update_many({'running':True},{'$set':{'running':False,'status':'failed',
            'message':'Máy chủ khởi động lại trong khi huấn luyện. Hãy tạo lần huấn luyện mới.','finished_at':stamp()}})
        seed(db)
        for job in db.find(VideoJob,{'status':{'$in':['queued','processing']}}):
            job.status = 'failed'; job.error = 'Tác vụ bị gián đoạn do máy chủ khởi động lại. Vui lòng tải lại video.'
            (UPLOADS / f'{job.id}.video').unlink(missing_ok=True)
        db.delete_many(LoginSession,{'expires_at':{'$lt':stamp()}})
        db.delete_many(ResetToken,{'expires_at':{'$lt':stamp()}})
        db.commit()
    if os.getenv('DEMO_AUTO_PREPARE','true').lower()=='true': start_demo()
    from .workflow_worker import start
    worker=start()
    try:yield
    finally:
        if worker:
            worker.cancel()
            try:await worker
            except asyncio.CancelledError:pass

app = FastAPI(title='SmartEye API', version='1.0.0', lifespan=lifespan)
app.include_router(map_router)
from .weather import router as weather_router
app.include_router(weather_router)
from .route_forecast import router as route_forecast_router
app.include_router(route_forecast_router)
app.include_router(demo_router)
from .calendar_forecast import router as calendar_router
app.include_router(calendar_router)
from .departure_planning import router as departure_router
app.include_router(departure_router)

@app.exception_handler(RequestValidationError)
async def invalid_request(request,exc):
    # Do not echo credentials or non-JSON NaN/Infinity values from a rejected body.
    return JSONResponse({'detail':[{key:row[key] for key in ('type','loc','msg')} for row in exc.errors()]},status_code=422)

@app.exception_handler(DuplicateKeyError)
async def duplicate_record(request,exc):
    return JSONResponse({'detail':'Dữ liệu đã tồn tại hoặc tác vụ đã được thực hiện. Vui lòng tải lại.'},status_code=409)

@app.exception_handler(PyMongoError)
async def mongo_unavailable(request,exc):
    return JSONResponse({'detail':'Không thể tải hoặc lưu dữ liệu lúc này. Vui lòng thử lại.'},status_code=503)
_requests = defaultdict(deque)
_rate_lock = threading.Lock()

@app.middleware('http')
async def guard(request, call_next):
    from .security import request_id
    correlation=str(uuid.uuid4())
    request_id.set(correlation)
    if request.method=='POST' and request.url.path=='/api/videos' and os.getenv('VIDEO_FEATURE_ENABLED','false').lower()!='true':
        return JSONResponse({'detail':'Chức năng nhận diện video đã được gỡ khỏi phiên bản này.'},status_code=410)
    if request.method not in ('GET','HEAD','OPTIONS'):
        origin = request.headers.get('origin')
        allowed = {str(request.base_url).rstrip('/'),os.getenv('APP_BASE_URL','http://localhost:5173')}
        # A local checkout may be run with APP_ENV=production for deployment parity.
        # Still accept the local Vite origins when the API itself is bound to loopback.
        loopback_hosts = {'localhost','127.0.0.1','::1'}
        local_origin = (urlparse(origin or '').hostname or '').lower() in loopback_hosts
        local_api = ((urlparse(str(request.base_url)).hostname or '').lower() in loopback_hosts
                     or (urlparse(os.getenv('APP_BASE_URL','')).hostname or '').lower() in loopback_hosts)
        if not PRODUCTION or local_api or local_origin:
            allowed |= {'http://127.0.0.1:5173','http://localhost:5173','http://127.0.0.1:8000','http://localhost:8000'}
        # Vite chooses the next free port when another dev server is running.
        # Permit loopback frontend ports only in local development.
        local_development = (not PRODUCTION and local_api and local_origin
                             and urlparse(origin or '').scheme in ('http', 'https'))
        if origin and origin.rstrip('/') not in allowed and not local_development:
            return JSONResponse({'detail':'Nguồn yêu cầu không được phép.'},status_code=403)
    path=request.url.path
    auth_attempt=path.startswith('/api/auth/') and path!='/api/auth/logout' and request.method=='POST'
    bucket = 'training' if path == '/api/forecast/runs' and request.method == 'POST' else 'auth' if auth_attempt else 'video' if path == '/api/videos' and request.method == 'POST' else 'route' if path in ('/api/routes/search','/api/routes/departures') else 'geocoding' if path=='/api/map/places' else 'general'
    limit = {'training':2,'auth':20,'video':5,'route':20,'geocoding':45,'general':180}[bucket]
    ip = request.client.host if request.client else 'unknown'
    key = (ip,bucket)
    with _rate_lock:
        clock = time.monotonic()
        timestamps = _requests[key]
        while timestamps and timestamps[0] < clock-60: timestamps.popleft()
        if len(timestamps) >= limit:
            return JSONResponse({'detail':'Bạn thao tác quá nhanh. Vui lòng chờ một phút.'},status_code=429,headers={'Retry-After':'60'})
        timestamps.append(clock)
        if len(_requests) > 10000:
            for old_key in list(_requests):
                if not _requests[old_key] or _requests[old_key][-1] < clock-60: del _requests[old_key]
    response = await call_next(request)
    response.headers['X-Request-ID']=correlation
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['Referrer-Policy'] = 'strict-origin-when-cross-origin'
    response.headers['Cache-Control'] = 'no-store'
    return response

def item(db, model, ident):
    row = db.get(model,ident)
    if not row: raise HTTPException(404,'Không tìm thấy dữ liệu.')
    return row

def camera_dict(c):
    return {k:getattr(c,k) for k in ('id','name','segment_id','active','capacity','low_threshold','high_threshold','roi','road_profile','analysis_job_id')}

def own(row, user):
    if row.user_id != user.id: raise HTTPException(403,'Bạn không có quyền truy cập dữ liệu này.')
    return row

def job_dict(j,summary=False):
    result={k:getattr(j,k) for k in ('id','camera_id','filename','status','progress','error','result','observed_at','created_at','camera_config','retain_video','history_published')}
    if summary and j.result:
        result['result']={**j.result,'samples':[]}
    return result

def cookie(response, token):
    response.set_cookie('smarteye_session',token,httponly=True,secure=COOKIE_SECURE,samesite='strict',max_age=7*86400,path='/')

@app.get('/api/health')
def health():
    get_database().command('ping')
    return {'status':'ok','database':'mongodb','time':stamp()}

@app.get('/api/config')
def config():
    from .password_recovery import settings
    channels=settings()
    return {**map_settings(),'google_routes_available':bool(os.getenv('GOOGLE_ROUTES_API_KEY')),'maps_browser_key':os.getenv('GOOGLE_MAPS_BROWSER_KEY',''),'video_available':os.getenv('VIDEO_FEATURE_ENABLED','false').lower()=='true' and MODEL_PATH.is_file(),'max_upload_mb':MAX_UPLOAD//1024//1024,'observation_ttl_minutes':TTL_MINUTES,'demo_available':demo_enabled(),'password_reset_available':any(channels.values()),'password_reset_channels':channels}

@app.post('/api/auth/register',status_code=201)
def register(body:S.Register,response:Response,db=Depends(get_db)):
    user = User(**body.model_dump(exclude={'password','password_confirmation'}),password=hash_password(body.password))
    db.add(user)
    try: db.commit()
    except DuplicateKeyError:
        db.rollback(); raise HTTPException(409,'Tên đăng nhập hoặc thông tin liên hệ đã được sử dụng.')
    from .business_common import log_event
    log_event(db,user.id,'register',str(user.id))
    return public_user(user)

@app.post('/api/auth/login')
def login(body:S.Login,response:Response,db=Depends(get_db)):
    user = db.find_one(User,{'$or':[{'email':body.email.strip().lower()},{'username':body.email.strip().lower()}]})
    if not user or not verify_password(body.password,user.password):
        raise HTTPException(401,'Tên đăng nhập hoặc mật khẩu không đúng.')
    if not user.active:raise HTTPException(403,'Tài khoản đang bị khóa.')
    cookie(response,create_session(db,user)); audit(db,user.id,'login'); db.commit()
    return public_user(user)

@app.post('/api/auth/logout')
def logout(request:Request,response:Response,db=Depends(get_db)):
    db.delete_many(LoginSession,{'token_hash':token_hash(request.cookies.get('smarteye_session',''))}); db.commit()
    response.delete_cookie('smarteye_session',path='/')
    return {'message':'Đã đăng xuất.'}

@app.get('/api/auth/me')
def me(user=Depends(optional_user)):
    return public_user(user) if user else None

@app.patch('/api/auth/profile')
def profile(body:S.ProfileInput,user=Depends(require_user),db=Depends(get_db)):
    from pymongo import ReturnDocument
    row=item(db,User,user.id)
    if body.revision is not None and body.revision!=row.profile_version:raise HTTPException(409,'Hồ sơ đã thay đổi. Vui lòng tải lại.')
    updates=body.model_dump(exclude_unset=True,exclude={'revision'})
    if 'notifications_enabled' in updates and not can(user,'alerts.view'):
        raise HTTPException(403,'Tùy chọn nhận cảnh báo dành cho Người dùng và Quản lý.')
    if updates.get('email') is None:updates.pop('email',None)
    result=db.database.users.find_one_and_update({'_id':user.id,'$or':[{'profile_version':row.profile_version},{'profile_version':{'$exists':False}}]},
        {'$set':{**updates,'profile_version':row.profile_version+1}},return_document=ReturnDocument.AFTER)
    if not result:raise HTTPException(409,'Hồ sơ đã thay đổi. Vui lòng tải lại.')
    return public_user(User.from_mongo(result))

@app.post('/api/auth/password')
def change_password(body:S.PasswordChange,response:Response,user=Depends(require_user),db=Depends(get_db)):
    row = item(db,User,user.id)
    if not verify_password(body.current_password,row.password): raise HTTPException(400,'Mật khẩu hiện tại không đúng.')
    row = db.update(User,user.id,{'password':hash_password(body.new_password)},condition={'auth_version':row.auth_version,'active':True},increment={'auth_version':1})
    if row is None:raise HTTPException(409,'Tài khoản đã thay đổi. Vui lòng đăng nhập lại.')
    db.delete_many(LoginSession,{'user_id':user.id}); audit(db,user.id,'password_changed'); db.commit()
    cookie(response,create_session(db,row))
    return {'message':'Đã đổi mật khẩu và thu hồi các phiên cũ.'}

@app.post('/api/auth/forgot-password')
def forgot_password(body:S.ResetRequest,tasks:BackgroundTasks,db=Depends(get_db)):
    from .password_recovery import request_code
    return request_code(body,db,tasks)

@app.post('/api/auth/verify-reset-otp')
def verify_reset_otp(body:S.VerifyResetOTP,db=Depends(get_db)):
    from .password_recovery import verify_code
    return verify_code(body,db)

@app.post('/api/auth/reset-password')
def reset_password(body:S.ResetPassword,db=Depends(get_db)):
    token = db.find_one(ResetToken,{'token_hash':token_hash(body.token),'expires_at':{'$gt':stamp()}})
    if not token: raise HTTPException(400,'Liên kết không hợp lệ hoặc đã hết hạn.')
    row = item(db,User,token.user_id)
    if not row.active: raise HTTPException(400,'Tài khoản đã bị khóa.')
    condition={'auth_version':token.auth_version,'active':True}
    if token.recovery_key:
        verified=db.database.password_otps.find_one({'_id':token.recovery_key,'challenge_hash':token.recovery_challenge_hash,
            'verified':True,'sent':True,'expires_at':{'$gt':stamp()}})
        if not verified:raise HTTPException(400,'Phiên đặt lại mật khẩu đã hết hạn. Vui lòng yêu cầu mã mới.')
        condition.update(email=token.contact_email,phone=token.contact_phone)
    changed=db.update(User,row.id,{'password':hash_password(body.password)},condition=condition,increment={'auth_version':1})
    if not changed: raise HTTPException(400,'Liên kết không hợp lệ hoặc đã hết hạn.')
    try:
        db.delete_many(ResetToken,{'user_id':row.id})
        db.delete_many(LoginSession,{'user_id':row.id})
        db.delete_many(PasswordOTP,{'user_id':row.id})
    except PyMongoError:
        logger.warning('Password reset token cleanup deferred')
    from .business_common import log_event
    log_event(db,row.id,'password_reset')
    return {'message':'Đã đặt lại mật khẩu. Vui lòng đăng nhập.'}

@app.get('/api/places')
def places(db=Depends(get_db)):
    result={p['node']:dict(p) for p in PLACES}
    for segment in db.find(Segment,{'active':True},sort=[('id',1)]):
        for node,point,label in ((segment.start_node,segment.geometry[0],'Đầu'),(segment.end_node,segment.geometry[-1],'Cuối')):
            result.setdefault(node,{'node':node,'name':f'{label} {segment.name}'[:120],'lat':point[0],'lng':point[1]})
    return list(result.values())

@app.get('/api/segments')
def segments(db=Depends(get_db),data_mode:Literal['observed','demo']='observed',user=Depends(optional_user)):
    observations={}
    if can(user,'traffic.view'):
        if data_mode=='observed':
            observations={key:observation_dict(row) for key,row in latest_observations(db).items()}
        elif demo_enabled() and demo_status(db.database)['ready']:
            observations=current_states(db.database)
    return [{**{k:getattr(s,k) for k in ('id','name','area','start_node','end_node','distance_km','geometry','active','is_demo','one_way')},
             'observation':observations.get(s.id)} for s in db.find(Segment,sort=[('id',1)])]

@app.get('/api/bootstrap')
def bootstrap(db=Depends(get_db),user=Depends(optional_user),data_mode:Literal['observed','demo']='observed'):
    camera_config=[camera_dict(c) for c in db.find(Camera,allowed_query(user))] if can(user,'network.manage') else []
    return {'places':places(db),'segments':segments(db,data_mode,user),'cameras':camera_config,
            'config':config(),'user':public_user(user) if user else None,'demo':demo_status(db.database)}

@app.post('/api/segments',status_code=201)
def add_segment(body:S.SegmentInput,user=Depends(permit('network.manage')),db=Depends(get_db)):
    require_global_scope(user)
    row=Segment(**body.model_dump()); db.add(row); audit(db,user.id,'segment_created',body.name); db.commit()
    return {'id':row.id}

@app.put('/api/segments/{ident}')
def edit_segment(ident:int,body:S.SegmentInput,user=Depends(permit('network.manage')),db=Depends(get_db)):
    check_segment_scope(user,ident)
    row=item(db,Segment,ident)
    if row.geometry != body.geometry and db.find_one(Observation,{'segment_id':ident}):
        raise HTTPException(409,'Đoạn đường đã có quan sát. Hãy ngừng đoạn cũ và tạo đoạn mới khi thay đổi vị trí để bảo toàn lịch sử.')
    for k,v in body.model_dump().items(): setattr(row,k,v)
    audit(db,user.id,'segment_updated',str(ident)); db.commit(); return {'id':row.id}

@app.delete('/api/segments/{ident}')
def disable_segment(ident:int,user=Depends(permit('network.manage')),db=Depends(get_db)):
    check_segment_scope(user,ident)
    row=item(db,Segment,ident); row.active=False
    for camera in db.find(Camera,{'segment_id':ident}): camera.active=False
    audit(db,user.id,'segment_disabled',str(ident));db.commit();return {'message':'Đã ngừng đoạn đường và các camera liên quan.'}

@app.get('/api/cameras')
def cameras(user=Depends(permit('network.manage')),db=Depends(get_db)):
    return [camera_dict(c) for c in db.find(Camera,allowed_query(user),sort=[('id',1)])]

@app.post('/api/cameras',status_code=201)
def add_camera(body:S.CameraInput,user=Depends(permit('network.manage')),db=Depends(get_db)):
    check_segment_scope(user,body.segment_id)
    item(db,Segment,body.segment_id)
    row = Camera(**body.model_dump()); db.add(row); audit(db,user.id,'camera_created',body.name); db.commit()
    return camera_dict(row)

@app.put('/api/cameras/{ident}')
def edit_camera(ident:int,body:S.CameraInput,user=Depends(permit('network.manage')),db=Depends(get_db)):
    row=item(db,Camera,ident); check_segment_scope(user,row.segment_id,body.segment_id); item(db,Segment,body.segment_id)
    if row.segment_id!=body.segment_id:
        row.preview_public=False;row.preview_job_id=None;row.preview_at=None;row.preview_mime=None
    for k,v in body.model_dump().items(): setattr(row,k,v)
    audit(db,user.id,'camera_updated',str(ident)); db.commit(); return camera_dict(row)

@app.delete('/api/cameras/{ident}')
def disable_camera(ident:int,user=Depends(permit('network.manage')),db=Depends(get_db)):
    row=item(db,Camera,ident); check_segment_scope(user,row.segment_id); row.active=False
    audit(db,user.id,'camera_disabled',str(ident)); db.commit(); return {'message':'Đã ngừng camera, lịch sử vẫn được bảo toàn.'}

@app.post('/api/observations',status_code=201)
def manual_observation(body:S.ObservationInput,user=Depends(permit('sources.manage')),db=Depends(get_db)):
    check_segment_scope(user,body.segment_id)
    segment = item(db,Segment,body.segment_id)
    if not segment.active: raise HTTPException(400,'Đoạn đường đã ngừng theo dõi.')
    if body.observed_at > now()+timedelta(seconds=30): raise HTTPException(422,'Không thể ghi quan sát trong tương lai.')
    row=Observation(**body.model_dump(exclude={'observed_at'}),user_id=user.id,density=classify(body.score),source='manual',observed_at=body.observed_at.isoformat())
    db.add(row); db.flush(); emit_alerts(db,row); audit(db,user.id,'manual_observation',str(body.segment_id)); db.commit()
    return observation_dict(row)

@app.post('/api/routes/search',dependencies=[Depends(permit('routes.search'))])
async def routes(body:S.RouteRequest,db=Depends(get_db)):
    # Provider route results are intentionally not persisted or used for training.
    return await search_routes(db,body)

@app.post('/api/videos',status_code=202)
async def upload_video(camera_id:int=Form(...),observed_at:str|None=Form(None),retain_video:bool=Form(False),file:UploadFile=File(...),user=Depends(traffic_member),db=Depends(get_db)):
    camera=item(db,Camera,camera_id)
    check_segment_scope(user,camera.segment_id)
    if not camera.active: raise HTTPException(400,'Camera đã ngừng hoạt động.')
    if not item(db,Segment,camera.segment_id).active: raise HTTPException(400,'Đoạn đường đã ngừng theo dõi.')
    if not MODEL_PATH.is_file(): raise HTTPException(503,'Chưa có mô hình YOLO. Quản trị viên cần tải trọng số theo README.')
    active_count = db.count(VideoJob,{'status':{'$in':['queued','processing']}})
    if active_count >= 5: raise HTTPException(429,'Hàng đợi phân tích đang đầy. Vui lòng chờ các video hiện tại hoàn tất.')
    filename = Path(file.filename or 'video.mp4').name[:180]
    if Path(filename).suffix.lower() not in ('.mp4','.avi','.mov','.mkv','.webm'):
        raise HTTPException(415,'Chỉ hỗ trợ MP4, AVI, MOV, MKV và WebM.')
    timestamp=None
    if observed_at:
        try:
            dt=datetime.fromisoformat(observed_at.replace('Z','+00:00'))
            if not dt.tzinfo or dt > now()+timedelta(seconds=30): raise ValueError()
            timestamp=dt.astimezone(timezone.utc).isoformat()
        except ValueError: raise HTTPException(422,'Thời gian quay video không hợp lệ hoặc nằm trong tương lai.')
    ident=str(uuid.uuid4()); path=UPLOADS/f'{ident}.video'; size=0
    try:
        with path.open('wb') as output:
            while chunk := await file.read(1024*1024):
                size += len(chunk)
                if size > MAX_UPLOAD: raise HTTPException(413,f'Video tối đa {MAX_UPLOAD//1024//1024} MB.')
                output.write(chunk)
        if not size: raise HTTPException(422,'Video rỗng.')
        job=VideoJob(id=ident,user_id=user.id,camera_id=camera.id,filename=filename,observed_at=timestamp,camera_config=camera_dict(camera),retain_video=retain_video)
        db.add(job); audit(db,user.id,'video_uploaded',ident); db.commit()
    except Exception:
        path.unlink(missing_ok=True); raise
    finally: await file.close()
    submit(ident)
    return job_dict(job)

@app.get('/api/videos')
def videos(user=Depends(traffic_member),db=Depends(get_db)):
    return [job_dict(j,summary=True) for j in db.find(VideoJob,{'user_id':user.id},sort=[('created_at',-1)],limit=50,exclude=['result.samples'])]

@app.get('/api/videos/{ident}')
def get_video(ident:str,user=Depends(traffic_member),db=Depends(get_db)):
    job=own(item(db,VideoJob,ident),user)
    camera=db.get(Camera,job.camera_id)
    return {**job_dict(job),'preview_shared':bool(camera and camera.preview_public and camera.preview_job_id==job.id)}

@app.get('/api/videos/{ident}/frames/{second}')
def frame(ident:str,second:int,user=Depends(traffic_member),db=Depends(get_db)):
    own(item(db,VideoJob,ident),user)
    path=UPLOADS/f'{ident}-{second}.jpg'
    if not path.is_file(): raise HTTPException(404,'Chưa có ảnh cho mốc thời gian này.')
    return FileResponse(path,media_type='image/jpeg')

@app.post('/api/videos/{ident}/cancel')
def cancel_video(ident:str,user=Depends(traffic_member),db=Depends(get_db)):
    job=own(item(db,VideoJob,ident),user)
    if job.status not in ('queued','processing'): raise HTTPException(409,'Tác vụ đã kết thúc.')
    job=db.update(VideoJob,ident,{'status':'cancelled'},condition={'status':{'$in':['queued','processing']}})
    if not job: raise HTTPException(409,'Tác vụ đã kết thúc.')
    return job_dict(job)

@app.delete('/api/videos/{ident}')
def delete_video(ident:str,user=Depends(traffic_member),db=Depends(get_db)):
    job=own(item(db,VideoJob,ident),user)
    if job.status in ('queued','processing'): raise HTTPException(409,'Hãy hủy tác vụ trước khi xóa.')
    for path in UPLOADS.glob(f'{job.id}-*.jpg'): path.unlink(missing_ok=True)
    (UPLOADS/f'{job.id}.video').unlink(missing_ok=True)
    (UPLOADS/f'{job.id}.retained').unlink(missing_ok=True)
    from .monitoring import media_folder
    try:
        folder=media_folder(job.camera_id,job.id)
        if folder.is_dir():
            for shared in folder.iterdir():
                if shared.is_file(): shared.unlink()
            folder.rmdir()
    except ValueError: pass
    camera=db.get(Camera,job.camera_id)
    if camera and camera.preview_job_id==job.id:
        db.update(Camera,camera.id,{'preview_public':False,'preview_job_id':None,'preview_at':None,'preview_mime':None})
    db.delete(job); audit(db,user.id,'video_deleted',ident); db.commit()
    return {'message':'Đã xóa kết quả và ảnh video. Quan sát đã công bố vẫn giữ nguồn gốc.'}

@app.post('/api/videos/{ident}/publish')
def publish_video(ident:str,options:S.PublishOptions|None=None,user=Depends(permit('sources.manage')),db=Depends(get_db)):
    from .monitoring import publish_job
    return publish_job(db,own(item(db,VideoJob,ident),user),user,options or S.PublishOptions())

@app.get('/api/favorites')
def favorites(user=Depends(permit('favorites.view')),db=Depends(get_db)):
    return [{'id':r.id,'name':r.name,'request':r.request} for r in db.find(Favorite,{'user_id':user.id},sort=[('id',-1)])]

@app.post('/api/favorites',status_code=201)
def add_favorite(body:S.FavoriteInput,user=Depends(permit('favorites.add')),db=Depends(get_db)):
    if db.count(Favorite,{'user_id':user.id}) >= 50: raise HTTPException(422,'Mỗi tài khoản lưu tối đa 50 hành trình.')
    request=body.request.model_dump(mode='json'); request['departure_at']=None
    # Save user's inputs only; no Google geometry or provider results.
    row=Favorite(user_id=user.id,name=body.name,request=request); db.add(row); db.commit()
    return {'id':row.id,'name':row.name,'request':row.request}

@app.delete('/api/favorites/{ident}')
def delete_favorite(ident:int,user=Depends(permit('favorites.delete')),db=Depends(get_db)):
    row=own(item(db,Favorite,ident),user); db.delete(row); db.commit(); return {'message':'Đã xóa hành trình.'}

@app.get('/api/alerts')
def alerts(user=Depends(permit('alerts.view')),db=Depends(get_db)):
    from .warnings import active_query
    active_warning_ids=db.database.traffic_warnings.distinct('_id',active_query(stamp()))
    rules=[{k:getattr(r,k) for k in ('id','segment_id','density','active')} for r in db.find(AlertRule,{'user_id':user.id})]
    notices=[{k:getattr(n,k) for k in ('id','message','read','created_at','warning_id')} for n in db.find(Notification,{'user_id':user.id,
        '$or':[{'warning_id':None},{'warning_id':{'$in':active_warning_ids}}]},sort=[('id',-1)],limit=100)]
    return {'rules':rules,'notifications':notices}

@app.post('/api/alerts',status_code=201)
def add_alert(body:S.RuleInput,user=Depends(permit('alerts.follow')),db=Depends(get_db)):
    item(db,Segment,body.segment_id)
    if db.find_one(AlertRule,{'user_id':user.id,'segment_id':body.segment_id,'density':body.density}):
        raise HTTPException(409,'Bạn đã theo dõi điều kiện này.')
    row=AlertRule(user_id=user.id,**body.model_dump()); db.add(row); db.commit(); return {'id':row.id}

@app.delete('/api/alerts/{ident}')
def remove_alert(ident:int,user=Depends(permit('alerts.follow')),db=Depends(get_db)):
    row=own(item(db,AlertRule,ident),user); db.delete(row); db.commit(); return {'message':'Đã bỏ theo dõi.'}

@app.post('/api/notifications/{ident}/read')
def read_notification(ident:int,user=Depends(permit('alerts.read')),db=Depends(get_db)):
    row=own(item(db,Notification,ident),user); row.read=True; db.commit(); return {'message':'Đã đánh dấu đã đọc.'}

def report_rows(db,user,segment_id=None,start=None,end=None):
    filters=allowed_query(user)
    if segment_id is not None:
        check_segment_scope(user,segment_id)
        filters['segment_id']=segment_id
    for value, comparator in ((start,True),(end,False)):
        if value:
            try:
                parsed=datetime.fromisoformat(value.replace('Z','+00:00'))
                if not parsed.tzinfo: raise ValueError()
            except ValueError: raise HTTPException(422,'Bộ lọc thời gian cần timestamp có múi giờ.')
            normalized=parsed.astimezone(timezone.utc).isoformat()
            filters.setdefault('observed_at',{})['$gte' if comparator else '$lte']=normalized
    return db.find(Observation,filters,sort=[('observed_at',-1)],limit=5000)

@app.get('/api/reports')
def reports(segment_id:int|None=None,start:str|None=None,end:str|None=None,user=Depends(permit('analytics.view')),db=Depends(get_db)):
    rows=report_rows(db,user,segment_id,start,end)
    return {'total':len(rows),'limit':5000,'distribution':{k:sum(r.density==k for r in rows) for k in ('LOW','NORMAL','HIGH')},'average_count':round(sum(r.count for r in rows)/len(rows),1) if rows else 0,'observations':[observation_dict(r) for r in rows]}

@app.get('/api/reports/export')
def export(segment_id:int|None=None,start:str|None=None,end:str|None=None,user=Depends(permit('analytics.export')),db=Depends(get_db)):
    rows=report_rows(db,user,segment_id,start,end); out=io.StringIO(); out.write('\ufeff'); writer=csv.writer(out)
    writer.writerow(['id','segment_id','density','score','vehicle_count','source','observed_at','note'])
    for r in rows:
        note=r.note
        if note.lstrip().startswith(('=','+','-','@')): note="'"+note
        writer.writerow([r.id,r.segment_id,r.density,r.score,r.count,r.source,r.observed_at,note])
    audit(db,user.id,'report_export',str(len(rows))); db.commit()
    return StreamingResponse(iter([out.getvalue()]),media_type='text/csv; charset=utf-8',headers={'Content-Disposition':'attachment; filename="smarteye-observations.csv"'})

@app.get('/api/admin/users')
def users(q:str='',user=Depends(admin),db=Depends(get_db)):
    filters={}
    if q: filters={'$or':[{'email':{'$regex':re.escape(q[:100]),'$options':'i'}},{'name':{'$regex':re.escape(q[:100]),'$options':'i'}}]}
    return [public_user(u) for u in db.find(User,filters,sort=[('id',1)],limit=200)]

@app.patch('/api/admin/users/{ident}')
def edit_user(ident:int,body:S.UserUpdate,user=Depends(admin),db=Depends(get_db)):
    from .accounts import apply_account
    return apply_account(db,user,ident,{'role':body.role,'active':body.active})

@app.post('/api/admin/users/{ident}/revoke')
def revoke(ident:int,user=Depends(admin),db=Depends(get_db)):
    item(db,User,ident); db.update(User,ident,{},increment={'auth_version':1}); db.delete_many(LoginSession,{'user_id':ident}); audit(db,user.id,'sessions_revoked',str(ident)); db.commit(); return {'message':'Đã thu hồi tất cả phiên đăng nhập.'}

@app.get('/api/admin/system')
def system(user=Depends(admin),db=Depends(get_db)):
    from .operations import redact
    entries=[]
    for row in db.find(Audit,sort=[('id',-1)],limit=100):
        entry={key:getattr(row,key) for key in ('id','user_id','action','detail','created_at')}
        entry['detail']=redact(entry['detail'])
        entries.append(entry)
    return {'model_ready':MODEL_PATH.is_file(),'model_name':MODEL_PATH.name,
            'google_ready':bool(os.getenv('GOOGLE_ROUTES_API_KEY')),
            'active_jobs':db.count(VideoJob,{'status':{'$in':['queued','processing']}}),'audit':entries}

from .monitoring import router as monitoring_router
app.include_router(monitoring_router)
from .public_cameras import router as public_camera_router
app.include_router(public_camera_router)
from .camera_video import router as camera_video_router
app.include_router(camera_video_router)
from .forecast_api import router as forecast_router
app.include_router(forecast_router)
from .traffic_metrics_api import router as traffic_metrics_router
app.include_router(traffic_metrics_router)
from .incidents import router as incidents_router
from .warnings import router as warnings_router
from .managed_rules import router as rules_router
from .sources import router as sources_router
from .accounts import router as accounts_router
from .road_service import router as road_router
from .operations import router as operations_router
for workflow_router in (incidents_router,warnings_router,rules_router,sources_router,accounts_router,road_router,operations_router):
    app.include_router(workflow_router)
