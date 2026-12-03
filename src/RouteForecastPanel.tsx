import {useEffect,useRef,useState} from 'react';
import L from 'leaflet';
import 'leaflet/dist/leaflet.css';
import {api,json} from './api';
import {Notice,Spinner} from './components';
import type {Segment,User,DataMode,Point} from './types';
import './route-forecast.css';

type Report={id:string;segment_id:number;lat:number;lng:number;incident_type:string;expires_at:string;verified:boolean};
type ForecastSegment={id:number;name:string;geometry:Point[];state:string;base_state:string|null;warning_score:number|null;reasons:string[];weather:{known:boolean;humidity:number;rain:number};is_demo:boolean};
type Forecast={horizon:number;issued_at:string;predicted_at:string;segments:ForecastSegment[];incidents:Report[];notice:string};
const colors:Record<string,string>={FREE:'#168653',SLOW:'#d69c0b',JAM:'#d33d48',UNKNOWN:'#86949c'};
const labels:Record<string,string>={FREE:'Thông thoáng',SLOW:'Di chuyển chậm',JAM:'Ùn tắc',UNKNOWN:'Chưa đủ dữ liệu'};
const kinds=[['accident','Tai nạn'],['flood','Ngập nước'],['roadwork','Thi công']] as const;
const text=(value:string)=>{const node=document.createElement('span');node.textContent=value;return node;};

export default function RouteForecastPanel({segments,user,onLogin,dataMode,tileUrl,routeIds}:{segments:Segment[];user:User|null;onLogin:()=>void;dataMode:DataMode;tileUrl?:string;routeIds:number[]}){
  const [ids,setIds]=useState<number[]>([]),[horizon,setHorizon]=useState(0),[direction,setDirection]=useState('forward');
  const [selected,setSelected]=useState<number|null>(null),[point,setPoint]=useState<Point|null>(null);
  const [value,setValue]=useState<Forecast|null>(null),[error,setError]=useState(''),[busy,setBusy]=useState(false),[sending,setSending]=useState(false),[message,setMessage]=useState(''),[version,setVersion]=useState(0);
  const host=useRef<HTMLDivElement>(null),map=useRef<L.Map|null>(null),layer=useRef<L.LayerGroup|null>(null),fitted=useRef('');
  const eligible=segments.filter(s=>s.active);
  useEffect(()=>{if(!ids.length&&segments.some(s=>s.active)){const first=segments.find(s=>s.active)!;setIds([first.id]);setSelected(first.id);}},[segments,ids.length]);
  const signature=ids.join(',');
  useEffect(()=>{if(!ids.length)return;let controller:AbortController|null=null;
    const load=async()=>{controller?.abort();controller=new AbortController();const signal=controller.signal;setBusy(true);setError('');setValue(null);
      try{const result=await api<Forecast>('/forecast/route',{...json({segment_ids:ids,horizon,direction,data_mode:dataMode}),signal});if(!signal.aborted)setValue(result);}
      catch(e){if(!signal.aborted)setError((e as Error).message);}finally{if(!signal.aborted)setBusy(false);}};
    void load();const timer=window.setInterval(()=>void load(),60000);return()=>{controller?.abort();window.clearInterval(timer);};
  },[signature,horizon,direction,dataMode,version]);
  useEffect(()=>{if(!host.current)return;const instance=L.map(host.current,{center:[21.03,105.83],zoom:13,scrollWheelZoom:false});map.current=instance;layer.current=L.layerGroup().addTo(instance);
    L.tileLayer(tileUrl||'https://tile.openstreetmap.org/{z}/{x}/{y}.png',{maxZoom:19,attribution:tileUrl?.includes('tomtom')?'© TomTom':'© OpenStreetMap contributors'}).addTo(instance);
    instance.on('click',(e:L.LeafletMouseEvent)=>setPoint([e.latlng.lat,e.latlng.lng]));
    const resize=new ResizeObserver(()=>instance.invalidateSize());resize.observe(host.current);
    return()=>{resize.disconnect();instance.remove();map.current=null;layer.current=null;fitted.current='';};
  },[tileUrl]);
  useEffect(()=>{const group=layer.current,instance=map.current;if(!group||!instance)return;group.clearLayers();
    const roads=value?.segments||segments.filter(s=>ids.includes(s.id)).map(s=>({...s,state:'UNKNOWN',reasons:[]}));
    const bounds=L.latLngBounds([]);
    roads.forEach(s=>{if(s.geometry.length<2)return;L.polyline(s.geometry,{color:colors[s.state]||colors.UNKNOWN,weight:s.id===selected?8:5}).bindTooltip(text(s.name+' · '+labels[s.state])).on('click',(e:L.LeafletMouseEvent)=>{L.DomEvent.stopPropagation(e);setSelected(s.id);setPoint([e.latlng.lat,e.latlng.lng]);}).addTo(group);s.geometry.forEach(p=>bounds.extend(p));});
    value?.incidents.forEach(r=>L.circleMarker([r.lat,r.lng],{radius:9,color:'#7d2634',fillColor:'#ffcc66',fillOpacity:1}).bindTooltip(text((kinds.find(k=>k[0]===r.incident_type)?.[1]||r.incident_type)+' · chưa xác minh · hết hạn '+new Date(r.expires_at).toLocaleTimeString('vi-VN'))).addTo(group));
    if(point)L.circleMarker(point,{radius:7,color:'#2365c9',fillOpacity:.6}).bindTooltip(text('Vị trí báo cáo đang chọn')).addTo(group);
    if(fitted.current!==signature&&bounds.isValid()){instance.fitBounds(bounds,{padding:[25,25],maxZoom:16});fitted.current=signature;}
  },[value,segments,signature,selected,point]);
  function selectIds(next:number[]){setIds(next);setSelected(next[0]??null);setPoint(null);setMessage('');}
  async function report(kind:string){if(!user){onLogin();return;}if(!selected||!point)return;setSending(true);setError('');setMessage('');
    try{await api('/incidents',json({segment_id:selected,lat:point[0],lng:point[1],incident_type:kind,direction}));setMessage('Đã ghi nhận báo cáo chưa xác minh, hiệu lực 45 phút.');setVersion(v=>v+1);}
    catch(e){setError((e as Error).message);}finally{setSending(false);}}
  const current=value?.segments.find(s=>s.id===selected);
  return <section className="card route-forecast-panel" aria-label="Dự báo đa mốc theo đoạn đường">
    <h2>Dự báo theo đoạn đường</h2><p>Chọn tối đa 10 đoạn trong mạng đường đã cấu hình. {dataMode==='demo'?'Đang dùng mô hình và lịch sử minh họa.':'Đang dùng quan trắc thực; đoạn thiếu mô hình sẽ hiển thị màu xám.'}</p>
    <label className="field">Các đoạn đường<select multiple value={ids.map(String)} onChange={e=>selectIds(Array.from(e.target.selectedOptions,o=>Number(o.value)).slice(0,10))}>{eligible.map(s=><option key={s.id} value={s.id}>{s.name}</option>)}</select></label>
    <p className="micro">Giữ Ctrl để chọn nhiều đoạn trên máy tính. Với tuyến TomTom chưa có trong mạng theo dõi, không có dự báo AI theo đoạn.</p>
    <button type="button" className="button" disabled={!routeIds.some(id=>eligible.some(s=>s.id===id))} onClick={()=>selectIds([...new Set(routeIds.filter(id=>eligible.some(s=>s.id===id)))].slice(0,10))}>Dùng các đoạn của hành trình đang chọn</button>
    <label className="field">Chiều đường<select value={direction} onChange={e=>{setDirection(e.target.value);setPoint(null);}}><option value="forward">Chiều thuận</option><option value="reverse">Chiều ngược</option></select></label>
    <div className="segmented" role="group" aria-label="Mốc dự báo tuyến đường">{[0,15,30,60].map(h=><button key={h} type="button" aria-pressed={horizon===h} className={horizon===h?'active':''} onClick={()=>setHorizon(h)}>{h===0?'Hiện tại':`+${h}p`}</button>)}</div>
    {busy&&<p role="status"><Spinner/> Đang cập nhật dự báo…</p>}{error&&<Notice kind="error">{error}</Notice>}{message&&<p role="status">{message}</p>}
    <div className="route-forecast-map" ref={host} role="region" aria-label="Bản đồ dự báo và sự cố"/>
    <div className="route-forecast-legend">{Object.entries(labels).map(([key,label])=><span key={key}><i style={{background:colors[key]}}/>{label}</span>)}</div>
    {value&&<p className="micro">Mốc dự báo: {new Date(value.predicted_at).toLocaleString('vi-VN')} · Tự cập nhật mỗi phút. {value.notice}</p>}
    <label className="field">Đoạn cần xem lý do / báo cáo<select value={selected??''} onChange={e=>{setSelected(Number(e.target.value));setPoint(null);}}>{eligible.filter(s=>ids.includes(s.id)).map(s=><option key={s.id} value={s.id}>{s.name}</option>)}</select></label>
    {current&&<div className="route-forecast-reasons"><h3>{current.name} · {labels[current.state]}</h3><ul>{current.reasons.map((r,i)=><li key={i}>{r}</li>)}</ul></div>}
    <h3>Báo cáo nhanh</h3><p>Chạm vị trí sự cố trên đoạn đường đã chọn, rồi bấm loại sự cố. Báo cáo tự hết hiệu lực sau 45 phút, chưa qua xác minh.</p>
    {point&&<p className="micro">Vị trí: {point[0].toFixed(5)}, {point[1].toFixed(5)}</p>}
    <div className="route-forecast-report">{kinds.map(([key,label])=><button key={key} type="button" className="button" disabled={sending||!point||!selected||busy} onClick={()=>void report(key)}>{label}</button>)}</div>
  </section>;
}
