import {useEffect, useState} from 'react';
import {CloudRain} from 'lucide-react';
import {api} from './api';

type Weather = {known:boolean;rain_mm:number|null;visibility_km:number|null;wind_kmh:number|null;at:string|null};
export default function RouteWeather({lat,lng,name,departure,title='Thời tiết điểm xuất phát'}:{lat:number;lng:number;name?:string;departure:string;title?:string}) {
  const [weather,setWeather]=useState<Weather|null>(null);
  const [error,setError]=useState('');
  const [revision,setRevision]=useState(0);
  useEffect(()=>{
    const controller=new AbortController();
    setWeather(null);setError('');
    const timer=window.setTimeout(()=>{
      const date=departure?new Date(departure):null;
      if(date&&Number.isNaN(date.getTime())){setError('Chọn giờ khởi hành hợp lệ để xem dự báo.');return;}
      const query=new URLSearchParams({lat:String(lat),lng:String(lng)});
      if(date)query.set('at',date.toISOString());
      api<Weather>(`/weather?${query}`,{signal:controller.signal}).then(setWeather).catch(e=>{
        if(!controller.signal.aborted)setError((e as Error).message);
      });
    },300);
    return ()=>{clearTimeout(timer);controller.abort();};
  },[lat,lng,departure,revision]);
  return <section className="card" aria-label={title}>
    <div className="section-title"><CloudRain size={20}/><h2>{title}</h2></div>
    <p>{name||`${lat.toFixed(4)}, ${lng.toFixed(4)}`} · {departure?'Theo giờ khởi hành':'Giờ hiện tại'}</p>
    {error?<p role="alert">{error}</p>:!weather?<p role="status">Đang lấy thời tiết…</p>:weather.known?<>
      <p><strong>{(weather.rain_mm??0)>=5?'Mưa lớn':(weather.rain_mm??0)>0?'Có mưa':'Không mưa'}</strong> · Lượng mưa {weather.rain_mm} mm · Gió {weather.wind_kmh} km/h · Tầm nhìn {weather.visibility_km} km</p>
      {weather.at&&<p className="micro">Mốc dữ liệu: {new Date(weather.at).toLocaleString('vi-VN')}</p>}
    </>:<p>Chưa lấy được dữ liệu thời tiết tại vị trí và thời điểm này.</p>}
    <p className="micro">Nguồn: <a href="https://open-meteo.com/" target="_blank" rel="noreferrer">Open-Meteo</a>. Dữ liệu mô hình khu vực; chưa dùng để chấm điểm tuyến đường.</p>
    <button type="button" className="text-button" onClick={()=>setRevision(v=>v+1)}>Làm mới thời tiết</button>
  </section>;
}
