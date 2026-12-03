"""Map forecasts with explicit provenance and bounded contextual warning scores."""
import logging
from datetime import timedelta
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from .db import get_db, now
from .models import Segment
from .history import LOCAL
from .openweather import get_weather_features, weather_warning
from .quick_incidents import active_reports, public_report

router = APIRouter()
LABELS = {'FREE':'Thông thoáng','SLOW':'Di chuyển chậm','JAM':'Ùn tắc'}

class RouteForecastInput(BaseModel):
    segment_ids: list[int] = Field(min_length=1, max_length=10)
    horizon: Literal[0,15,30,60] = 15
    direction: Literal['forward','reverse'] = 'forward'
    data_mode: Literal['observed','demo'] = 'observed'

def base_forecast(database, road, body, issue):
    if body.data_mode == 'demo':
        if body.direction != 'forward': return None, 'Bộ minh họa chưa hỗ trợ chiều ngược.'
        from .demo_data import require_active, rows_for
        from .camera_forecast import predict_samples
        active = require_active(database)
        rows = rows_for(database, active, road.id, issue-timedelta(hours=2), issue)
        if not rows: return None, 'Chưa có lịch sử minh họa.'
        latest = rows[-1]
        if body.horizon == 0:
            label = ('FREE','SLOW','JAM')[latest['severity']]
            return {'label':label, 'predicted_speed_kmh':latest['speed_kmh'], 'source':'synthetic_history'}, None
        sample = dict(latest, second=0, motion_known=False)
        result = predict_samples(database, road.id, [sample], {'low_threshold':.25,'high_threshold':.6},
            issue=issue, horizons=(body.horizon,))
        prediction = result['timeline'][0]['predictions'][0]
        return {'label':prediction['congestion_label'], 'probabilities':prediction['congestion_probabilities'],
                'predicted_speed_kmh':prediction.get('predicted_speed_kmh'), 'source':'XGBoost_demo'}, None
    if body.horizon == 0:
        row = database.traffic_windows.find_one({'segment_id':road.id, 'direction':body.direction,
            'usable':True, 'is_demo':False, 'window_end':{'$gte':(issue-timedelta(minutes=10)).isoformat(), '$lte':issue.isoformat()}}, sort=[('window_end',-1)])
        if not row or row.get('verified_state') not in LABELS:
            return None, 'Chưa có trạng thái quan trắc đã xác minh trong 10 phút gần đây.'
        return {'label':row['verified_state'], 'source':'verified_observation'}, None
    from .traffic_forecast import predict
    result = predict(database, road.id, body.direction)
    match = next((p for p in result.get('predictions',[]) if p['horizon_minutes']==body.horizon), None)
    return match, result.get('message') if not match else None

@router.post('/api/forecast/route')
def route_forecast(body: RouteForecastInput, db=Depends(get_db)):
    issue = now(); output = []
    roads = []
    for ident in dict.fromkeys(body.segment_ids):
        road = db.get(Segment, ident)
        if not road or not road.active: raise HTTPException(404, 'Đoạn đường không tồn tại.')
        if body.direction == 'reverse' and road.one_way: raise HTTPException(422, 'Tuyến có đoạn đường một chiều.')
        roads.append(road)
    incidents = active_reports(db.database, [r.id for r in roads], at=issue, direction=body.direction)
    for road in roads:
        geometry = road.geometry if body.direction == 'forward' else list(reversed(road.geometry))
        center = geometry[len(geometry)//2] if geometry else None
        weather = get_weather_features(*center) if center else get_weather_features(float('nan'),0)
        reports = [r for r in incidents if r['segment_id']==road.id]
        reasons = []
        try:
            base, unavailable = base_forecast(db.database, road, body, issue)
        except Exception:
            logging.getLogger(__name__).exception('Segment forecast unavailable: %s', road.id)
            base, unavailable = None, 'Chưa đủ mô hình hoặc dữ liệu cho mốc này.'
        if unavailable: reasons.append(unavailable)
        if base: reasons.append(f"Nguồn {'minh họa' if body.data_mode=='demo' else 'quan trắc/mô hình'}: {LABELS.get(base['label'], base['label'])}.")
        target = issue+timedelta(minutes=body.horizon)
        local = target.astimezone(LOCAL)
        if local.weekday()<5 and (7<=local.hour<9 or 16<=local.hour<19):
            reasons.append('Mốc giờ đi làm/đi học thường gặp; riêng khung giờ không đủ để kết luận ùn tắc.')
        rain_bonus = weather_warning(weather)
        incident_bonus = min(.3, .1*len({r['incident_type'] for r in reports}))
        if weather['known']:
            reasons.append(f"Thời tiết hiện tại: {weather['condition']}, mưa {weather['rain']} mm/h, độ ẩm {weather['humidity']}%.")
        else: reasons.append(weather['message'])
        if reports: reasons.append(f'{len(reports)} báo cáo cộng đồng chưa xác minh đang hiệu lực; cộng {incident_bonus:.0%} điểm cảnh báo.')
        if rain_bonus: reasons.append(f'Thời tiết xấu: cộng {rain_bonus:.0%} điểm cảnh báo theo quy tắc.')
        if body.horizon and reports: reasons.append('Báo cáo hiện tại là tín hiệu cảnh báo, không khẳng định sự cố còn tồn tại tại giờ dự báo.')
        probabilities = base.get('probabilities') if base else None
        base_score = (probabilities['JAM'] + .5*probabilities.get('SLOW',0)) if probabilities else ({'FREE':.1,'SLOW':.5,'JAM':.85}.get(base['label']) if base else None)
        score = min(1., base_score+rain_bonus+incident_bonus) if base_score is not None else None
        state = ('FREE' if score<.35 else 'SLOW' if score<.7 else 'JAM') if score is not None else 'UNKNOWN'
        output.append({'id':road.id,'name':road.name,'geometry':geometry,'state':state,
            'base_state':base['label'] if base else None, 'base_probabilities':probabilities,
            'warning_score':score, 'adjustments':{'weather':rain_bonus,'incidents':incident_bonus},
            'predicted_speed_kmh':base.get('predicted_speed_kmh') if base else None,
            'reasons':reasons,'weather':weather,'is_demo':body.data_mode=='demo'})
    return {'horizon':body.horizon,'issued_at':issue.isoformat(),
        'predicted_at':(issue+timedelta(minutes=body.horizon)).isoformat(),'segments':output,
        'incidents':[public_report(r) for r in incidents],
        'notice':'Màu thể hiện điểm cảnh báo kết hợp mô hình và quy tắc, không phải xác suất đã hiệu chuẩn. Màu xám: thiếu dữ liệu. Thời tiết hiện tại được giữ làm giả định cho các mốc gần.'}
