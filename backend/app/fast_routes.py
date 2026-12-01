"""Rank cached, preprocessed road candidates using fresh traffic and priorities."""
import asyncio
import copy
import os
import time
import unicodedata

import httpx
from fastapi import HTTPException
from .models import Segment

_cache={}
_locks={}


def clean(name):
    text=''.join(c for c in unicodedata.normalize('NFD',name.lower().replace('đ','d')) if not unicodedata.combining(c))
    return text.removeprefix('pho ').removeprefix('duong ').strip()


async def candidates(req):
    # Motorcycle access differs from driving; never substitute a bicycle profile.
    if req.mode=='TWO_WHEELER' and not os.getenv('TOMTOM_API_KEY','').strip():
        from .motorcycle_routes import candidates as motorcycle_candidates
        return await motorcycle_candidates(req)
    tomtom_key=os.getenv('TOMTOM_API_KEY','').strip()
    if tomtom_key:
        from urllib.parse import quote
        coords=f'{req.origin.lat:.6f},{req.origin.lng:.6f}:{req.destination.lat:.6f},{req.destination.lng:.6f}'
        mode='motorcycle' if req.mode=='TWO_WHEELER' else 'car'
        params={'key':tomtom_key,'traffic':'true','travelMode':mode,
                'maxAlternatives':2,'computeTravelTimeFor':'all','sectionType':'traffic'}
        if req.mode=='TWO_WHEELER':params['avoid']='motorways'
        cache_key=('tomtom-v2',coords,mode)
        cached=_cache.get(cache_key)
        if cached and time.monotonic()-cached[0]<600:return copy.deepcopy(cached[1])
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(12,connect=4),follow_redirects=False) as client:
                url='https://api.tomtom.com/routing/1/calculateRoute/'+quote(coords,safe=':,')+'/json'
                route_types=('fastest','short','shortest')
                responses=await asyncio.gather(*(client.get(url,params={**params,'routeType':route_type})
                    for route_type in route_types),return_exceptions=True)
            successful=[];statuses=[];timed_out=False
            for route_type,response in zip(route_types,responses):
                if isinstance(response,BaseException):
                    timed_out|=isinstance(response,httpx.TimeoutException)
                    continue
                if response.status_code>=400:
                    statuses.append(response.status_code)
                    continue
                try: data=response.json()
                except ValueError: continue
                successful.extend((route_type,route) for route in data.get('routes',[]))
            if not successful:
                if 429 in statuses:raise HTTPException(429,'TomTom đang giới hạn lượt tìm. Vui lòng thử lại sau.')
                if timed_out:raise HTTPException(504,'TomTom phản hồi chậm. Vui lòng thử lại.')
                if statuses:raise HTTPException(502,'TomTom chưa trả được tuyến. Kiểm tra quyền Routing API của khóa và thử lại.')
            normalized=[];seen=set()
            for route_type,route in successful:
                summary=route.get('summary',{});points=[];steps=[]
                for leg in route.get('legs',[]):
                    coords_list=[[float(p['longitude']),float(p['latitude'])] for p in leg.get('points',[]) if isinstance(p,dict)]
                    points.extend(coords_list if not points else coords_list[1:])
                    if coords_list:
                        steps.append({'name':'','distance':float(leg.get('summary',{}).get('lengthInMeters',0)),
                                      'duration':float(leg.get('summary',{}).get('travelTimeInSeconds',0)),
                                      'geometry':{'coordinates':coords_list}})
                if len(points)<2:continue
                signature=tuple((round(lon,4),round(lat,4)) for lon,lat in points)
                if signature in seen:continue
                seen.add(signature)
                normalized.append({'duration':float(summary.get('travelTimeInSeconds',0)),
                    'distance':float(summary.get('lengthInMeters',0)),'route_type':route_type,
                    'geometry':{'coordinates':points},'legs':[{'steps':steps}],
                    'waypoints':[{'location':[req.origin.lng,req.origin.lat],'distance':0},
                                 {'location':[req.destination.lng,req.destination.lat],'distance':0}]})
            if not normalized:raise HTTPException(404,'TomTom không tìm thấy tuyến phù hợp cho hai vị trí này.')
            raw={'code':'Ok','routes':normalized,'waypoints':normalized[0]['waypoints']}
            if len(_cache)>=128:_cache.pop(next(iter(_cache)))
            _cache[cache_key]=(time.monotonic(),raw)
            return raw
        except HTTPException:raise
        except httpx.TimeoutException:raise HTTPException(504,'TomTom phản hồi chậm. Vui lòng thử lại.') from None
        except (httpx.RequestError,ValueError,KeyError,TypeError):raise HTTPException(502,'Không đọc được kết quả tìm đường TomTom.') from None
    base=os.getenv('OSRM_URL','https://router.project-osrm.org').rstrip('/')
    coords=f'{req.origin.lng:.6f},{req.origin.lat:.6f};{req.destination.lng:.6f},{req.destination.lat:.6f}'
    key=(base,coords)
    cached=_cache.get(key)
    if cached and time.monotonic()-cached[0]<600:return copy.deepcopy(cached[1])
    # Single flight for repeated identical requests. Locks are removed after use.
    lock=_locks.setdefault(key,asyncio.Lock())
    try:
        async with lock:
            cached=_cache.get(key)
            if cached and time.monotonic()-cached[0]<600:return copy.deepcopy(cached[1])
            try:
                async with httpx.AsyncClient(timeout=httpx.Timeout(9,connect=4),headers={'User-Agent':'SmartEye/1.0 (educational routing)'}) as client:
                    response=await client.get(f'{base}/route/v1/driving/{coords}',params={
                        'overview':'full','geometries':'geojson','alternatives':'true','steps':'true','radiuses':'200;200'})
                if response.status_code==429:raise HTTPException(429,'Nguồn bản đồ đang giới hạn lượt tìm. Vui lòng chờ rồi thử lại.')
                if response.status_code>=400:raise HTTPException(502,'Nguồn tìm đường chưa sẵn sàng. Vui lòng thử lại.')
                raw=response.json()
            except httpx.TimeoutException:raise HTTPException(504,'Nguồn tìm đường phản hồi chậm. Vui lòng thử lại sau vài giây.') from None
            except (httpx.RequestError,ValueError):raise HTTPException(502,'Không kết nối được nguồn tìm đường.') from None
            if raw.get('code')!='Ok' or not raw.get('routes'):raise HTTPException(404,'Không tìm thấy đường cho hai ghim này. Thử đặt ghim sát lối vào đường.')
            if any(p.get('distance',201)>200 for p in raw.get('waypoints',[])):raise HTTPException(422,'Ghim cách đường ô tô quá xa. Chọn lại lối vào đường, trong 200 m.')
            if len(_cache)>=128:_cache.pop(next(iter(_cache)))
            _cache[key]=(time.monotonic(),raw)
            return copy.deepcopy(raw)
    finally:
        if not lock.locked():_locks.pop(key,None)


async def fast_routes(db,req):
    from .routing import route_evidence,rank_routes,normalized_weights
    raw=await candidates(req)
    roads=db.find(Segment,{'active':True})
    # Demo names intentionally map only to the user's selected simulated mode.
    eligible=roads if req.traffic_mode=='demo' else [s for s in roads if not s.is_demo]
    names={clean(s.get('name','')) for item in raw['routes'][:3] for leg in item.get('legs',[]) for s in leg.get('steps',[])}
    matched=[r for r in eligible if any(clean(alias) in names for alias in r.name.replace('–','-').split('-'))]
    evidence=route_evidence(db,req,matched)
    routes=[]
    for index,item in enumerate(raw['routes'][:3]):
        geometry=[[p[1],p[0]] for p in item['geometry']['coordinates']]
        steps=[s for leg in item.get('legs',[]) for s in leg.get('steps',[])]
        names=list(dict.fromkeys(s.get('name','') for s in steps if s.get('name')))
        seconds=float(item['duration']);distance=float(item['distance'])/1000
        known_km=high_km=exposure=0.;matches={}
        for step in steps:
            name=clean(step.get('name',''));length=float(step.get('distance',0))/1000
            if not name or length<=0:continue
            match=next((r for r in eligible if any(clean(alias)==name for alias in r.name.replace('–','-').split('-'))),None)
            observation=evidence.get(match.id) if match else None
            if observation is None:continue
            density=observation.density;known_km+=length
            risk={'LOW':.05,'NORMAL':.35,'HIGH':1.}[density];exposure+=risk*length
            high_km+=length if density=='HIGH' else 0
            # Only explicit synthetic mode adjusts the provider's reference ETA.
            if req.traffic_mode=='demo':seconds+=float(step.get('duration',0))*({'LOW':1.,'NORMAL':1.5,'HIGH':3.}[density]-1)
            step_geometry=[[p[1],p[0]] for p in step.get('geometry',{}).get('coordinates',[])]
            if match.id not in matches:matches[match.id]={'id':match.id,'name':match.name,'distance_km':0.,'density':density,
                'source':observation.source,'geometry':step_geometry,'is_demo':req.traffic_mode=='demo'}
            matches[match.id]['distance_km']+=length
        unknown=max(0,distance-known_km);exposure+=.5*unknown
        provider_prefix='tomtom' if os.getenv('TOMTOM_API_KEY','').strip() else 'osm'
        routes.append({'id':f'{provider_prefix}-fast-{index}','name':' → '.join(names[:5]) or f'Tuyến {index+1}',
            'route_type':item.get('route_type','fastest'),
            'duration_seconds':max(1,round(seconds)),'distance_km':round(distance,2),'risk':round(min(1,exposure/max(distance,.001)),3),
            'risk_exposure_km':exposure,'high_share':high_km/max(distance,.001),'unknown_share':min(1,unknown/max(distance,.001)),
            'geometry':geometry,'segments':list(matches.values()),'traffic_intervals':[]})
    routes=rank_routes(routes,req.weights)
    best_index=int(routes[0]['id'].rsplit('-',1)[1])
    waypoints=raw['routes'][best_index].get('waypoints',raw.get('waypoints',[]))
    snaps=[{'label':label,'point':[p['location'][1],p['location'][0]],'distance_km':p['distance']/1000,'way_id':0}
           for label,p in zip(('origin','destination'),waypoints)]
    motorcycle=req.mode=='TWO_WHEELER'
    return routes,{'scope':'tomtom_candidates' if os.getenv('TOMTOM_API_KEY','').strip() else 'valhalla_candidates' if motorcycle else 'osrm_candidates','algorithm':None,'agreement':None,'primary_search':{},
        'normalized_weights':normalized_weights(req.weights),'references':{'time_seconds':min(r['duration_seconds'] for r in routes),
        'distance_km':min(r['distance_km'] for r in routes)},'snaps':snaps,
        'note':('Chấm điểm các phương án fastest, short và shortest của TomTom theo ưu tiên đã chọn; yêu cầu tránh cao tốc cho xe máy.' if motorcycle and os.getenv('TOMTOM_API_KEY','').strip() else
                'Chấm điểm các phương án fastest, short và shortest của TomTom theo thời gian, khoảng cách và dữ liệu mật độ đã có.' if os.getenv('TOMTOM_API_KEY','').strip() else
                'Xếp hạng các tuyến xe máy do Valhalla cung cấp, đã loại tuyến có cao tốc; không chạy A* trên đồ thị nội bộ của dịch vụ.' if motorcycle else
                'Xếp hạng các tuyến OSRM cung cấp theo thời gian và khoảng cách; không chạy A* trên đồ thị nội bộ của OSRM.')}
