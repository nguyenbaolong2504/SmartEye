"""Short-lived, unverified community reports, separate from reviewed incidents."""
from datetime import timedelta
from typing import Literal
from hashlib import sha256
from pydantic import BaseModel, Field, ConfigDict
from fastapi import HTTPException
from .db import now
from .models import Segment
from .business_common import position_on_road

class IncidentReport(BaseModel):
    model_config = ConfigDict(extra='forbid')
    segment_id: int = Field(ge=1)
    lat: float = Field(ge=-90, le=90, allow_inf_nan=False)
    lng: float = Field(ge=-180, le=180, allow_inf_nan=False)
    incident_type: Literal['accident', 'flood', 'roadwork']
    direction: Literal['forward', 'reverse'] = 'forward'

def public_report(row):
    return {**{k:row[k] for k in ('segment_id','lat','lng','incident_type','direction')},
            'id':row['_id'], 'created_at':row['created_at'].isoformat(),
            'expires_at':row['expires_at'].isoformat(), 'verified':False}

def active_reports(database, segment_ids=None, at=None, direction=None):
    query = {'expires_at':{'$gt':at or now()}}
    if segment_ids is not None: query['segment_id'] = {'$in':segment_ids}
    if direction: query['direction'] = direction
    return list(database.incident_reports.find(query).sort('created_at', -1).limit(200))

def submit_report(db, body, user):
    road = db.get(Segment, body.segment_id)
    if not road or not road.active: raise HTTPException(404, 'Không tìm thấy tuyến đường.')
    if road.one_way and body.direction == 'reverse': raise HTTPException(422, 'Đường này chỉ có một chiều.')
    position_on_road([body.lat, body.lng], road)
    clock = now()
    # Deterministic per-user/road/type key makes retries idempotent and prevents stacking.
    key = sha256(f'{user.id}:{body.segment_id}:{body.direction}:{body.incident_type}'.encode()).hexdigest()
    previous = db.database.incident_reports.find_one({'_id':key,'expires_at':{'$gt':clock}})
    if previous: return public_report(previous)
    if db.database.incident_reports.count_documents({'user_id':user.id,'created_at':{'$gt':clock-timedelta(minutes=1)}}) >= 5:
        raise HTTPException(429, 'Bạn báo cáo quá nhanh. Hãy thử lại sau một phút.')
    row = {'_id':key, **body.model_dump(), 'user_id':user.id,
           'created_at':clock, 'expires_at':clock+timedelta(minutes=45)}
    db.database.incident_reports.replace_one({'_id':key}, row, upsert=True)
    return public_report(row)
