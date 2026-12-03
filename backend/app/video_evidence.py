"""Temporal evidence from tracked detections, not a calibrated traffic probability."""
import math
from statistics import median

def finite(value, default=0.):
    return float(value) if isinstance(value,(int,float)) and not isinstance(value,bool) and math.isfinite(value) else default

def assess_video(frames, end):
    # Equal time bins prevent a burst of duplicated/high-FPS frames from voting
    # more strongly than a longer interval. Missing bins break a queue streak.
    start=max(0.,end-10.)
    bins={}
    for frame in frames:
        at=finite(frame.get('second'),-1)
        if not start<=at<end:continue
        bins.setdefault(int(at-start),[]).append(frame)
    rows=[];shake=False
    for key,group in sorted(bins.items()):
        tracked=[f for f in group if f.get('motion_known') and
                 finite(f.get('motion_coverage'))>=.5 and
                 0<=finite(f.get('stopped_share'),-1)<=1]
        known=len(tracked)>=len(group)*.5
        count=median(finite(f.get('count')) for f in group)
        occupancy=median(finite(f.get('occupancy')) for f in group)
        stopped=median(finite(f['stopped_share']) for f in tracked) if known else None
        coverage=median(min(1.,finite(f.get('motion_coverage'))) for f in group)
        for f in group:
            shift=f.get('camera_shift') or [0,0]
            if math.hypot(finite(shift[0])/max(1,finite(f.get('width'),1)),finite(shift[1])/max(1,finite(f.get('height'),1)))>.01:
                shake=True
        rows.append(dict(bin=key,known=known,count=count,occupancy=occupancy,stopped=stopped,coverage=coverage,
                         queue=bool(known and stopped>=.7 and count>=5 and occupancy>=.2)))
    known=[r for r in rows if r['known']]
    expected=max(1,math.ceil(end-start-1e-6))
    coverage=sum(r['coverage'] for r in rows)/expected
    support=sum(r['queue'] for r in rows)/expected
    longest=run=0;previous=None
    for row in rows:
        run=(run+1 if previous is not None and row['bin']==previous+1 else 1) if row['queue'] else 0
        longest=max(longest,run);previous=row['bin']
    duration=min(10.,end-start)
    stopped=median(r['stopped'] for r in known) if known else None
    enough=duration>=4 and len(known)>=max(3,expected*.6) and not shake
    persistent=enough and duration>=8 and support>=.6 and longest>=6
    state='UNKNOWN'
    if enough:
        state='QUEUED' if persistent else 'SLOW' if stopped>=.4 else 'MOVING'
    reasons=[]
    if duration<8:reasons.append('Clip/đoạn quan sát dưới 8 giây: chưa đủ để xác nhận hàng chờ kéo dài.')
    if len(known)<expected*.6:reasons.append('Chưa theo dõi được đủ xe qua các khoảng thời gian.')
    if shake:reasons.append('Có dịch chuyển ảnh lớn; chuyển động tương đối có thể sai.')
    if coverage<.7:reasons.append('Độ bao phủ theo dõi dưới 70%; xe bị che khuất có thể bị bỏ sót.')
    if any(f.get('traffic_metrics',{}).get('quality',{}).get('camera_stable') is False for f in frames):
        reasons.append('Camera chưa ổn định để suy ra tốc độ km/h; chỉ dùng chuyển động tương đối.')
    reasons.append('Clip ngắn không phân biệt chắc chắn hàng chờ đèn đỏ với ùn tắc kéo dài.')
    trend=None
    if len(known)>=6:
        midpoint=start+(end-start)/2
        first=[r['stopped'] for r in known if start+r['bin']<midpoint]
        last=[r['stopped'] for r in known if start+r['bin']>=midpoint]
        if first and last:trend=median(last)-median(first)
    return dict(version=1,state=state,quality='limited' if enough else 'low',
        observed_seconds=duration,valid_seconds=len(known),tracking_coverage=round(coverage,3),
        stopped_share=stopped,queue_support=round(support,3),longest_queue_seconds=min(duration,longest),
        persistent_queue=persistent,stopped_trend=trend,reasons=reasons,
        note='Chỉ mô tả đoạn video; chưa phải kiểm chứng dự báo tương lai.')
