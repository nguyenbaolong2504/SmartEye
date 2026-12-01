"""Bounded, cached OSM services. No public Nominatim autocomplete is used."""
import asyncio
import gzip
import hashlib
import json
import math
import os
import threading
import time
from urllib.parse import quote
from collections import OrderedDict
from pathlib import Path
from typing import Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from .config import DATA
from .security import check_permission, optional_user

router = APIRouter(prefix='/api/map', tags=['Street map'])
_cache = OrderedDict()
_lock = threading.Lock()
_reservations = {}
_roads_busy = threading.Lock()
ATTRIBUTION = '© OpenStreetMap contributors · ODbL'


def settings():
    tomtom = bool(os.getenv('TOMTOM_API_KEY', '').strip())
    return {
        'osm_available': not tomtom and os.getenv('OSM_ENABLED', 'true').lower() == 'true',
        'osm_tile_url': '/api/map/tomtom/tiles/{z}/{x}/{y}.png' if tomtom else os.getenv('OSM_TILE_URL', 'https://tile.openstreetmap.org/{z}/{x}/{y}.png'),
        'osm_attribution': ATTRIBUTION,
        'address_search_available': tomtom or bool(os.getenv('PHOTON_URL', 'https://photon.komoot.io').strip()),
        'tomtom_available': tomtom,
    }


@router.get('/tomtom/tiles/{z}/{x}/{y}.png')
async def tomtom_map_tile(z: int, x: int, y: int):
    """Proxy raster map tiles so the TomTom key remains on the backend."""
    key = os.getenv('TOMTOM_API_KEY', '').strip()
    if not key:
        raise HTTPException(404, 'TomTom chưa được cấu hình.')
    if not 0 <= z <= 19 or not 0 <= x < 2**z or not 0 <= y < 2**z:
        raise HTTPException(422, 'Ô bản đồ không hợp lệ.')
    url=f'https://api.tomtom.com/map/1/tile/basic/main/{z}/{x}/{y}.png'
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(10,connect=3),follow_redirects=False) as client:
            response=await client.get(url,params={'key':key,'tileSize':256,'view':'Unified'})
        if response.status_code != 200:
            raise HTTPException(502, 'TomTom chưa trả được ô bản đồ. Hãy kiểm tra quyền Map Display API của khóa.')
        from fastapi.responses import Response
        return Response(response.content, media_type='image/png', headers={'Cache-Control':'public, max-age=300'})
    except httpx.HTTPError:
        raise HTTPException(502, 'Không kết nối được bản đồ TomTom.') from None


@router.get('/tomtom/flow/{z}/{x}/{y}.png')
async def tomtom_traffic_tile(z: int, x: int, y: int):
    """Proxy TomTom's live relative traffic flow tiles."""
    key = os.getenv('TOMTOM_API_KEY', '').strip()
    if not key:
        raise HTTPException(404, 'TomTom chưa được cấu hình.')
    if not 0 <= z <= 19 or not 0 <= x < 2**z or not 0 <= y < 2**z:
        raise HTTPException(422, 'Ô bản đồ không hợp lệ.')
    url=f'https://api.tomtom.com/traffic/map/4/tile/flow/relative/{z}/{x}/{y}.png'
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(10,connect=3),follow_redirects=False) as client:
            response=await client.get(url,params={'key':key,'tileSize':256,'thickness':10})
        if response.status_code != 200:
            raise HTTPException(502, 'TomTom chưa trả được dữ liệu luồng giao thông. Hãy kiểm tra quyền Traffic API của khóa.')
        from fastapi.responses import Response
        return Response(response.content, media_type='image/png', headers={'Cache-Control':'public, max-age=60'})
    except httpx.HTTPError:
        raise HTTPException(502, 'Không kết nối được luồng giao thông TomTom.') from None


async def fetch_json(url, *, params=None, data=None, service='photon'):
    # One process-wide reservation queue, rather than one limit per visitor.
    with _lock:
        clock = time.monotonic()
        ready = max(clock, _reservations.get(service, 0))
        if ready-clock > 3:
            raise HTTPException(503, 'Dịch vụ bản đồ đang bận. Vui lòng thử lại sau ít giây.')
        _reservations[service] = ready + (2 if service == 'overpass' else .6)
    await asyncio.sleep(max(0, ready-time.monotonic()))
    headers = {'User-Agent': os.getenv('OSM_USER_AGENT', 'SmartEye/1.0 (+https://github.com/nguyenbaolong2504/SmartEye)'),
               'Accept': 'application/json', 'Accept-Language': 'vi,en;q=0.7'}
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(22,connect=6) if service == 'overpass' else 12, follow_redirects=False) as client:
            async with client.stream('POST' if data is not None else 'GET', url, params=params, data=data, headers=headers) as response:
                if response.status_code == 429:
                    raise HTTPException(503, 'Nguồn bản đồ đang giới hạn truy cập. Vui lòng thử lại sau.')
                if response.status_code != 200:
                    if service=='overpass':
                        raise HTTPException(503,'Nguồn mạng đường OSM đang bận hoặc chưa sẵn sàng. Giữ nguyên ghim và thử lại sau ít phút.')
                    raise HTTPException(502, 'Nguồn bản đồ chưa trả được dữ liệu. Vui lòng thử lại hoặc chọn ghim trên bản đồ.')
                chunks=[];size=0
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > (28_000_000 if service == 'overpass' else 1_000_000):
                        raise HTTPException(422, 'Vùng tìm kiếm quá lớn. Hãy chọn hai điểm gần hơn.')
                    chunks.append(chunk)
                return json.loads(b''.join(chunks))
    except httpx.TimeoutException:
        raise HTTPException(504, 'Nguồn bản đồ phản hồi chậm. Vui lòng thử lại sau.') from None
    except (httpx.RequestError, ValueError, TypeError):
        raise HTTPException(502, 'Không đọc được dữ liệu từ nguồn bản đồ.') from None


def _address(feature, scope='hanoi'):
    prop=feature.get('properties', {});point=feature.get('geometry', {}).get('coordinates', [])
    if len(point)<2: return None
    lng,lat=map(float,point[:2])
    bounds=(8,24,102,111) if scope=='vn' else (20.5,21.5,105.2,106.2)
    south,north,west,east=bounds
    if not (math.isfinite(lat) and math.isfinite(lng) and south<=lat<=north and west<=lng<=east): return None
    if scope=='vn' and prop.get('countrycode') and str(prop['countrycode']).upper()!='VN':return None
    street=' '.join(str(prop[k]) for k in ('housenumber','street') if prop.get(k))
    parts=list(dict.fromkeys(str(v) for v in [prop.get('name'),street,prop.get('locality'),prop.get('district'),prop.get('city'),prop.get('state')] if v))
    name=', '.join(parts)[:240] or f'{lat:.6f}, {lng:.6f}'
    return {'id':f"{prop.get('osm_type','')}{prop.get('osm_id','')}-{lat}-{lng}", 'name':name,
            'lat':lat,'lng':lng,'accuracy':'house' if prop.get('housenumber') else 'street' if prop.get('street') or prop.get('osm_key')=='highway' else 'place',
            'source':'tomtom' if os.getenv('TOMTOM_API_KEY','').strip() else 'photon'}


@router.get('/places')
async def find_places(q: str=Query(min_length=3,max_length=240),scope:Literal['hanoi','vn']='hanoi',user=Depends(optional_user)):
    check_permission(user,'forecast.view' if scope=='vn' else 'routes.search')
    tomtom_key=os.getenv('TOMTOM_API_KEY','').strip()
    base=os.getenv('PHOTON_URL','https://photon.komoot.io').strip().rstrip('/')
    if not tomtom_key and (not settings()['osm_available'] or not base):
        raise HTTPException(503,'Tìm địa chỉ chưa được bật. Bạn có thể chọn vị trí trên bản đồ.')
    if len(q.strip())<3: raise HTTPException(422,'Nhập ít nhất 3 ký tự địa chỉ.')
    key=(scope,q.strip().casefold())
    with _lock:
        cached=_cache.get(key)
        if cached and cached[0]>time.monotonic(): return cached[1]
    if tomtom_key:
        params={'key':tomtom_key,'limit':7,'countrySet':'VN','language':'vi-VN'}
        if scope=='hanoi':params.update({'lat':21.03,'lon':105.82,'radius':50000})
        output=await fetch_json('https://api.tomtom.com/search/2/geocode/'+quote(q.strip(),safe='')+'.json',params=params,service='tomtom-search')
        features=[{'geometry':{'coordinates':[item['position']['lon'],item['position']['lat']]},'properties':{
            'name':item.get('address',{}).get('freeformAddress') or item.get('poi',{}).get('name') or q.strip(),
            'countrycode':item.get('address',{}).get('countryCode'),'street':item.get('address',{}).get('streetName'),
            'housenumber':item.get('address',{}).get('streetNumber'),'city':item.get('address',{}).get('municipality'),
            'district':item.get('address',{}).get('municipalitySubdivision'),'osm_id':item.get('id','')}} for item in output.get('results',[]) if item.get('position')]
        output={'features':features}
    else:
        filters={'countrycode':'VN','bbox':'102,8,111,24'} if scope=='vn' else {'bbox':'105.2,20.5,106.2,21.5','lat':21.03,'lon':105.82}
        output=await fetch_json(base+'/api/',params={'q':q.strip(),'limit':7,**filters})
    if not isinstance(output,dict) or not isinstance(output.get('features'),list):
        raise HTTPException(502,'Nguồn địa chỉ trả dữ liệu không hợp lệ.')
    rows=[];seen=set()
    try:
        for feature in output['features'][:30]:
            row=_address(feature,scope)
            if row and row['id'] not in seen: rows.append(row);seen.add(row['id'])
    except (ValueError,TypeError,AttributeError):
        raise HTTPException(502,'Nguồn địa chỉ trả dữ liệu không hợp lệ.') from None
    result={'places':rows[:7],'attribution':'TomTom' if tomtom_key else ATTRIBUTION,'notice':'Chọn kết quả rồi kiểm tra ghim. Dữ liệu có thể thiếu số nhà/ngõ; ghim trên bản đồ xác định vị trí mong muốn.'}
    with _lock:
        _cache[key]=(time.monotonic()+300,result)
        _cache.move_to_end(key)
        while len(_cache)>256: _cache.popitem(last=False)
    return result


def road_bounds(origin,destination):
    from .graph_search import haversine
    if haversine(origin,destination)>20:
        raise HTTPException(422,'Bản thử nghiệm hỗ trợ hai điểm cách nhau tối đa 20 km trong khu vực Hà Nội.')
    south=max(20.5,math.floor((min(origin[0],destination[0])-.018)/.02)*.02)
    west=max(105.2,math.floor((min(origin[1],destination[1])-.018)/.02)*.02)
    north=min(21.5,math.ceil((max(origin[0],destination[0])+.018)/.02)*.02)
    east=min(106.2,math.ceil((max(origin[1],destination[1])+.018)/.02)*.02)
    if (north-south)*(east-west)>.07:
        raise HTTPException(422,'Vùng đường cần tải quá lớn. Hãy chọn hành trình ngắn hơn.')
    return tuple(round(x,5) for x in (south,west,north,east))


async def load_roads(bounds):
    endpoint=os.getenv('OVERPASS_URL','https://overpass-api.de/api/interpreter').strip()
    key=hashlib.sha256((endpoint+repr(bounds)+'v1').encode()).hexdigest()
    folder=DATA/'osm-cache';path=folder/(key+'.json.gz')
    if path.is_file() and time.time()-path.stat().st_mtime<6*3600:
        try:
            with gzip.open(path,'rt',encoding='utf-8') as stream: return json.load(stream)
        except (OSError,ValueError,EOFError): pass
    if not _roads_busy.acquire(blocking=False):
        raise HTTPException(503,'Đang tải mạng đường cho một yêu cầu khác. Vui lòng thử lại sau ít giây.')
    try:
        bbox=','.join(map(str,bounds))
        query=f'''[out:json][timeout:25][maxsize:33554432];
way["highway"~"^(motorway|trunk|primary|secondary|tertiary|unclassified|residential|living_street|service|motorway_link|trunk_link|primary_link|secondary_link|tertiary_link|track|pedestrian)$"]({bbox})->.roads;
rel(bw.roads)["type"="restriction"]->.restrictions;
(.roads;.restrictions;node(w.roads););out body qt;'''
        endpoints=[endpoint]
        fallback=os.getenv('OVERPASS_FALLBACK_URL','https://overpass.private.coffee/api/interpreter').strip()
        if fallback and fallback!=endpoint: endpoints.append(fallback)
        for index,url in enumerate(endpoints):
            try:
                result=await fetch_json(url,data={'data':query},service='overpass')
                break
            except HTTPException as exc:
                if index==len(endpoints)-1 or exc.status_code not in (502,503,504): raise
        if not isinstance(result,dict) or result.get('remark') or not isinstance(result.get('elements'),list):
            raise HTTPException(502,'Nguồn đường chưa hoàn tất vùng dữ liệu. Vui lòng thử lại.')
        if len(result['elements'])>120000:
            raise HTTPException(422,'Mạng đường quá lớn cho bản thử nghiệm. Hãy chọn hành trình ngắn hơn.')
        folder.mkdir(exist_ok=True)
        # Cache contains public road data/bounds, not address queries or user identity.
        try:
            with gzip.open(path,'wt',encoding='utf-8') as stream: json.dump(result,stream,separators=(',',':'))
            files=sorted(folder.glob('*.json.gz'),key=lambda file:file.stat().st_mtime)
            for old in files[:-8]: old.unlink(missing_ok=True)
        except OSError: pass  # A full/read-only disk must not invalidate a computed route.
        return result
    finally:
        _roads_busy.release()
