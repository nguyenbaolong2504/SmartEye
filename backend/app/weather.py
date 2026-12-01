"""Regional weather available independently of camera analysis."""
from datetime import datetime, timezone, timedelta
from fastapi import APIRouter, Query, HTTPException
from .camera_context import weather_at

router = APIRouter()

@router.get('/api/weather')
def regional_weather(lat: float = Query(ge=-90, le=90),
                     lng: float = Query(ge=-180, le=180),
                     at: datetime | None = None):
    issue = at or datetime.now(timezone.utc)
    if issue.tzinfo is None:
        raise HTTPException(422, 'Giờ xem thời tiết cần có múi giờ.')
    if abs((issue - datetime.now(timezone.utc)).total_seconds()) > timedelta(days=7).total_seconds():
        raise HTTPException(422, 'Chỉ xem thời tiết trong vòng 7 ngày.')
    return weather_at((lat, lng), issue)
