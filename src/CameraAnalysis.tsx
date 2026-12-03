import {useEffect,useRef,useState} from 'react';
import {ArrowRight,CheckCircle2,Clock3,HelpCircle,TriangleAlert} from 'lucide-react';
import {api,json} from './api';
import {Modal,Notice,Spinner} from './components';
import {ConditionsSummary} from './CameraConditions';
import CameraProbabilityExplanation from './CameraProbabilityExplanation';
import {congestionIndex} from './congestionIndex';
import type {CameraAnalysisData,CameraForecast,CameraPrediction} from './cameraAnalysisData';

const states=['FREE','SLOW','JAM'] as const;
// Keep a value below the 80% threshold below 80% when displaying it, too.
const timeText=(second:number)=>`${String(Math.floor(second/60)).padStart(2,'0')}:${String(Math.floor(second%60)).padStart(2,'0')}`;
function distribution(item:CameraPrediction){
  const p=item.congestion_probabilities;
  if(!p||states.some(key=>!Number.isFinite(p[key])||p[key]<0||p[key]>1))return null;
  if(Math.abs(states.reduce((sum,key)=>sum+p[key],0)-1)>.001)return null;
  return p;
}

export default function CameraAnalysis({view,forecastUrl,allowForecast}:{
  view:{data:CameraAnalysisData;error:string;reload:()=>void};forecastUrl?:string;allowForecast:boolean;
}){
  const [horizon,setHorizon]=useState(15);
  const [result,setResult]=useState<CameraForecast|null>(null);
  const [busy,setBusy]=useState(false),[error,setError]=useState(''),[explaining,setExplaining]=useState(false);
  const request=useRef<AbortController|null>(null);
  const data=view.data;
  useEffect(()=>()=>request.current?.abort(),[]);
  useEffect(()=>{request.current?.abort();setResult(null);setBusy(false);setError('');setExplaining(false);},[data.analysis_id]);
  function select(minutes:number){
    request.current?.abort();setHorizon(minutes);setResult(null);setBusy(false);setError('');setExplaining(false);
  }
  async function analyze(){
    if(!forecastUrl||!data.analysis_id)return;
    request.current?.abort();const controller=new AbortController();request.current=controller;
    setBusy(true);setError('');setResult(null);
    try{
      const value=await api<CameraForecast>(forecastUrl.replace(/^\/api(?=\/)/,''),{
        ...json({horizon_minutes:horizon,analysis_id:data.analysis_id,whole_video:true}),signal:controller.signal,
      });
      if(controller.signal.aborted)return;
      const item=value.timeline?.[0]?.predictions?.[0];
      if(value.analysis_id!==data.analysis_id||value.scope!=='video'||value.timeline.length!==1||value.timeline[0].predictions.length!==1||item?.horizon_minutes!==horizon||!distribution(item)){
        throw new Error('Chưa có tỷ lệ phù hợp cho video này. Vui lòng thử phân tích lại.');
      }
      setResult(value);
    }catch(reason){if(!controller.signal.aborted)setError((reason as Error).message);}
    finally{if(!controller.signal.aborted)setBusy(false);}
  }
  if(!allowForecast)return null;
  if(view.error)return <section className="camera-analysis"><Notice kind="error">{view.error}<button className="text-button" onClick={view.reload}>Thử tải kết quả</button></Notice></section>;
  if(data.state!=='completed')return <section className="camera-analysis"><h3>Phân tích video</h3><p>{['queued','processing'].includes(data.state)&&<Spinner/>} {data.message}</p>{['queued','processing'].includes(data.state)&&<progress aria-label="Tiến độ phân tích" max={100} value={data.progress}/>}</section>;
  const item=result?.timeline[0].predictions[0];
  const p=item?distribution(item):null;
  const index=congestionIndex(item?.predicted_speed_kmh,item?.free_flow_speed_kmh);
  const jamPercent=p?Math.round(p.JAM*1000)/10:0;
  const clearPercent=Math.round((100-jamPercent)*10)/10;
  const finalState=p&&p.JAM>=.5?'JAM':'FREE';
  const meetsThreshold=!!p&&item?.decision?.eligible!==false&&Math.max(p.JAM,1-p.JAM)>=.8;
  const basis=result?.basis;
  const summary=result?.summary;
  const geometry=result?.road_geometry;
  const metrics=summary?.traffic_metrics;
  const show=(value:number|null|undefined,unit='')=>value==null?'Chưa đủ dữ liệu':`${value.toLocaleString('vi-VN',{maximumFractionDigits:1})}${unit}`;
  return <section className="camera-analysis" aria-label="Phân tích video camera">
    <div className="camera-analysis-intro"><Clock3 size={20}/><div><h3>Đường sắp tới thế nào?</h3><p>Chọn thời gian bạn muốn xem trước.</p></div></div>
    <div className="camera-horizons" role="group" aria-label="Thời gian dự báo">{[15,30,60].map(minutes=><button type="button" key={minutes} aria-pressed={horizon===minutes} onClick={()=>select(minutes)}>{minutes===60?'1 giờ':`${minutes} phút`}</button>)}</div>
    <button type="button" className="button primary camera-analyze-button" disabled={busy||!data.analysis_id||!forecastUrl} onClick={()=>void analyze()}>{busy?<><Spinner/>Đang phân tích…</>:<>Phân tích<ArrowRight size={16}/></>}</button>
    {error&&<Notice kind="error">{error}</Notice>}
    {!result&&!error&&!busy&&<p className="camera-analysis-hint">Nhấn Phân tích để xem khả năng thông thoáng hoặc ùn tắc sau {horizon===60?'1 giờ':`${horizon} phút`}.</p>}
    {summary?.assessment&&<div className="camera-result" aria-label="Hiện trạng quan sát trong video"><h4>Trong đoạn video</h4><p>{({QUEUED:'Hàng xe đứng hoặc nhích chậm kéo dài',SLOW:'Nhiều xe di chuyển chậm',MOVING:'Phần lớn xe theo dõi đang di chuyển',UNKNOWN:'Chưa đủ dữ liệu chuyển động'} as Record<string,string>)[summary.assessment.state]}</p><p className="micro">Theo dõi được khoảng {Math.round(summary.assessment.tracking_coverage*100)}% xe · Chất lượng {summary.assessment.quality==='low'?'thấp':'còn hạn chế'}. Đây là hiện trạng clip, không phải kết quả sau {horizon} phút.</p></div>}
    {result&&item&&p&&<div className={`camera-result ${meetsThreshold?finalState:'uncertain'}`} role="status" aria-live="polite">
      <div className="camera-result-kicker">Sau {horizon===60?'1 giờ':`${horizon} phút`}{result.reference_at&&<> · {new Date(new Date(result.reference_at).getTime()+horizon*60000).toLocaleTimeString('vi-VN',{timeZone:'Asia/Ho_Chi_Minh',hour:'2-digit',minute:'2-digit'})}</>}</div>
      <div className="camera-result-signal">{!meetsThreshold?<HelpCircle size={18}/>:finalState==='JAM'?<TriangleAlert size={18}/>:<CheckCircle2 size={18}/>}<span>Dự báo từ phân tích video</span></div>
      <h4>{finalState==='JAM'?'Khả năng ùn tắc':'Khả năng không ùn tắc'}</h4>
      <strong className="camera-result-percentage">{(finalState==='JAM'?jamPercent:clearPercent).toLocaleString('vi-VN')}%</strong>
      {!meetsThreshold&&<p>Điểm dự báo hoặc chất lượng quan sát chưa đạt điều kiện kết luận của dự án. Tỷ lệ chỉ là ước lượng.</p>}
      <button type="button" className="text-button camera-why" onClick={()=>setExplaining(true)}><HelpCircle size={15}/>Xem vì sao</button>
    </div>}
    <p className="camera-analysis-note">Bản chạy thử dùng XGBoost và lịch sử minh họa. Tỷ lệ là điểm ước lượng của kết quả đang hiển thị, chưa phải xác suất đã kiểm chứng thực tế.</p>
    {explaining&&result&&item&&p&&<Modal title={`Vì sao có kết quả sau ${horizon===60?'1 giờ':`${horizon} phút`}?`} onClose={()=>setExplaining(false)}>
      <div className="camera-forecast-explanation">
        <p>Điểm tính được: ùn tắc {jamPercent.toLocaleString('vi-VN')}%; không ùn tắc {clearPercent.toLocaleString('vi-VN')}%. Ngưỡng đánh dấu đủ căn cứ của dự án: 80%.</p>
        {summary?.assessment&&<><h3>Chất lượng và chuyển động</h3><p>{summary.assessment.valid_seconds} khoảng một giây có đủ theo dõi; hàng chờ liên tiếp dài nhất {summary.assessment.longest_queue_seconds.toFixed(1)} giây. {summary.assessment.stopped_trend!=null&&('Tỷ lệ xe chậm thay đổi '+(summary.assessment.stopped_trend*100).toFixed(1)+' điểm % giữa đầu và cuối đoạn.')}</p><ul>{summary.assessment.reasons.map((reason,i)=><li key={i}>{reason}</li>)}</ul></>}
        <CameraProbabilityExplanation prediction={item} result={result}/>
        <p>Không ùn tắc = 100% − tỷ lệ ùn tắc, gồm cả di chuyển chậm nếu có. Hiển thị khả năng có điểm cao hơn cùng tỷ lệ tính được. Nếu chưa đạt 80% trước khi làm tròn, kèm ghi chú chưa đủ căn cứ; không nâng điểm để đạt ngưỡng. Tỷ lệ được làm tròn một chữ số thập phân. CI bên dưới là chỉ số độ trễ riêng.</p>
        <h3>Cách xác định mức độ giao thông</h3>
        <p>CI = tốc độ thông thoáng ÷ tốc độ dự báo − 1 = (thời gian dự báo − thời gian thông thoáng) ÷ thời gian thông thoáng trên cùng đoạn đường.</p>
        {index&&<p><b>{item.free_flow_speed_kmh} ÷ {item.predicted_speed_kmh} − 1 = {Number.isFinite(index.ci)?index.ci.toLocaleString('vi-VN',{maximumFractionDigits:3}):'∞'} → {index.label}.</b> {index.explanation} Tốc độ bằng 0 nghĩa là chưa xác định thời gian đi hết đoạn.</p>}
        <p>Ngưỡng dự án: CI dưới 0,25 → thông thoáng; từ 0,25 đến dưới 0,75 → đông/chậm; từ 0,75 → ùn tắc. Đây là quy ước của dự án.</p>
        <p>XGBoost dự báo tốc độ từ lịch sử minh họa, thời gian, đặc trưng video và điều kiện có thông tin. Chưa có STGNN được huấn luyện, dữ liệu GPS đồng bộ, chu kỳ đèn hoặc mô hình lan truyền ùn tắc giữa các tuyến. Giờ cao điểm không đủ để khẳng định chắc chắn ùn tắc.</p>
        <h3>Video đã cho thấy gì?</h3>
        {summary&&<p>Xem đoạn {timeText(summary.start_second)}–{timeText(summary.end_second)} ở cuối video ({summary.frames} khung hình). Số xe điển hình là {summary.median_count}; mức mật độ điển hình {Math.round(summary.median_score*100)}%. Lấy trung vị của đoạn này để giảm ảnh hưởng của một khung hình bất thường.</p>}
        {basis&&<p>Khung hình đại diện lúc {timeText(basis.second)} có {basis.count} xe: {basis.vehicle_counts.car} ô tô, {basis.vehicle_counts.motorcycle} xe máy, {basis.vehicle_counts.bus} xe buýt, {basis.vehicle_counts.truck} xe tải. Số này minh họa một khung hình; kết quả phân tích dùng cả đoạn nêu trên.</p>}
        <p>Xe được nhận diện và theo dõi trong vùng đường. Không cộng xe của các khung hình thành mật độ, vì cùng một xe có thể xuất hiện nhiều lần. Xe bị che khuất hoặc quá nhỏ vẫn có thể bị bỏ sót.</p>
        {metrics&&<><h3>Các phép đo từ video</h3><div className="table-wrap"><table><thead><tr><th>Thông tin</th><th>Kết quả</th><th>Cách tính</th></tr></thead><tbody>
          <tr><td>Xe qua vạch</td><td>{result.measurements?.crossings??'—'} lượt</td><td>Mỗi mã xe cắt vạch được tính một lần</td></tr>
          <tr><td>Lưu lượng quy đổi</td><td>{show(metrics.flow_veh_per_hour,' xe/giờ')}</td><td>Lượt xe qua vạch ÷ số giây quan sát × 3.600</td></tr>
          <tr><td>Mật độ trên đoạn đường</td><td>{show(metrics.density_veh_per_km,' xe/km')}</td><td>Xe đang hiện diện ÷ chiều dài đã đo</td></tr>
          <tr><td>Tốc độ đang quan sát</td><td>{show(metrics.avg_speed_kmh,' km/h')}</td><td>Quãng đường đã hiệu chuẩn ÷ thời gian × 3,6</td></tr>
          <tr><td>Mức giảm tốc</td><td>{show(metrics.congestion_index==null?null:metrics.congestion_index*100,'%')}</td><td>1 − tốc độ quan sát ÷ tốc độ thông thoáng</td></tr>
          <tr><td>Thời gian so với thông thoáng</td><td>{show(metrics.travel_time_index,' lần')}</td><td>Tốc độ thông thoáng ÷ tốc độ quan sát</td></tr>
        </tbody></table></div><p>Clip ngắn chưa phải một ô quan trắc đủ 5 phút. {result.measurements?.count_line_verified?'Vạch đếm đã được xác nhận.':'Vạch đếm đang dùng để chạy thử.'} {!metrics.quality?.speed_calibrated&&'Chưa có hiệu chuẩn mặt đường để công bố tốc độ thực; không đổi chuyển động trong ảnh thành km/h.'}</p></>}
        {item.predicted_speed_kmh!=null&&<><h3>Dự tính sau {horizon} phút</h3><p>Tốc độ khoảng <b>{show(item.predicted_speed_kmh,' km/h')}</b>; mức giảm tốc khoảng <b>{show((item.predicted_congestion_index??0)*100,'%')}</b> so với mức thông thoáng {item.free_flow_speed_kmh} km/h. {item.predicted_travel_time_index!=null&&`Thời gian đi qua cùng đoạn đường khoảng ${item.predicted_travel_time_index.toLocaleString('vi-VN',{maximumFractionDigits:1})} lần khi thông thoáng.`}</p><p>Đây là dự tính từ lịch sử minh họa. Tốc độ được dự báo riêng; mức giảm tốc khác với CI độ trễ phía trên.</p></>}
        {geometry&&<><h3>Đã xét đường rộng hay hẹp thế nào?</h3><p>Vùng quan sát rộng {geometry.road_width_m} m, dài {geometry.observed_length_m} m; sức chứa ước tính {geometry.capacity_pcu} ô tô quy đổi.</p><p>Xe quy đổi = ô tô + 0,25 × xe máy + 3 × xe buýt + 2,5 × xe tải. Sức chứa = diện tích mặt đường sử dụng ÷ {geometry.car_space_m2} m². Mức sử dụng = xe quy đổi ÷ sức chứa.</p>{summary?.median_load_ratio!=null&&<p>Mức sử dụng điển hình trong đoạn đã xem: {Math.round(summary.median_load_ratio*100)}%. {summary.motion_known?`Khoảng ${Math.round((summary.stopped_share??0)*100)}% xe đủ dữ liệu theo dõi đang đứng hoặc nhích chậm.`:'Chưa đủ dữ liệu để đánh giá chuyển động.'}</p>}<p>Đây là kích thước và hệ số chạy thử. Nhiều xe trên đường rộng chưa đủ để kết luận ùn tắc; cần xét cả chuyển động và diễn biến theo thời gian.</p></>}
        <h3>Lịch sử và điều kiện xung quanh</h3>
        {item.history&&<p>Trong {item.history.lookback_days} ngày trước mốc dự báo, có {item.history.matching_days} {item.history.day_type?.toLowerCase()||'ngày tương tự'} có dữ liệu lúc {item.history.hour}: {item.history.free_days??0} ngày thông thoáng, {item.history.slow_days??0} ngày di chuyển chậm và {item.history.jam_days} ngày ùn tắc. Lịch sử chỉ hỗ trợ kết luận, không thể thay thế hình ảnh đang xem.</p>}
        <ConditionsSummary value={result.conditions}/>
        <details className="camera-explanation-details"><summary>Mô hình và giới hạn dữ liệu</summary><p>Kết luận dùng tốc độ dự báo và CI độ trễ. Điểm ghép phần trăm cũ không quyết định mức giao thông này. Thời tiết thiếu được ghi nhận là chưa biết; chưa có dữ liệu xác minh tác động trường học, sự kiện hoặc các tuyến lân cận.</p>
          {result.evaluation?.[String(horizon)]&&<p>Trên phần dữ liệu minh họa giữ riêng để kiểm tra, mô hình sau {horizon} phút phân loại đúng khoảng {Math.round(result.evaluation[String(horizon)].test.accuracy*100)}% trường hợp. Đây là kết quả thử mô hình, không phải độ chính xác của riêng lượt phân tích này.</p>}
          {result.evaluation?.[String(horizon)]?.speed&&<p>Sai số tốc độ trung bình trên dữ liệu minh họa giữ riêng: {show(result.evaluation[String(horizon)].speed!.test_mae_kmh,' km/h')}. So với giữ nguyên tốc độ hiện tại: {show(result.evaluation[String(horizon)].speed!.persistence_mae_kmh,' km/h')}.</p>}
          <p>Lịch sử 60 phút dùng 11 mốc minh họa và mốc mới nhất được tổng hợp từ video. Tỷ lệ của cách ghép này chưa được kiểm chứng ngoài đường; không khẳng định đếm đúng mọi xe hoặc dự báo thực tế chính xác 80–90%.</p>
          {result.reference_at&&<p>Mốc tình huống video chạy thử: {new Date(result.reference_at).toLocaleString('vi-VN',{timeZone:'Asia/Ho_Chi_Minh'})}. Đây không phải thời điểm quay đã xác minh.</p>}
        </details>
      </div>
    </Modal>}
  </section>;
}
