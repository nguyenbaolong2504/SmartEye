import type {CameraForecast,CameraPrediction} from './cameraAnalysisData';

const percent=(value:number)=>`${(value*100).toLocaleString('vi-VN',{maximumFractionDigits:2})}%`;
export default function CameraProbabilityExplanation({prediction,result}:{prediction:CameraPrediction;result:CameraForecast}) {
  const decision=prediction.decision;
  if(!decision)return <p className="micro">Kết quả cũ chưa có số liệu giải thích cách ghép tỷ lệ.</p>;
  const e=decision.evidence,w=decision.weights;
  const rows=[
    {label:'Mô hình dự báo',risk:e.model_jam,weight:w.model},
    {label:prediction.history?.state_probabilities?'Lịch sử cùng giờ':'Lịch sử thiếu: dùng điểm mô hình',risk:e.monthly_jam,weight:w.monthly_history},
    {label:'Mật độ và chuyển động trong video',risk:e.video_congestion,weight:w.current_video},
    {label:'Điều kiện đường và thời tiết',risk:e.conditions,weight:w.conditions},
  ];
  const base=rows.reduce((sum,row)=>sum+row.risk*row.weight,0);
  const risk=decision.state==='JAM'?decision.probability:1-decision.probability;
  const agreement=rows.filter(row=>row.risk>=.6).length>=2;
  const beforeLimit=base+(agreement?.08:0);
  return <div className="camera-inline-explanation" aria-label="Cách tính tỷ lệ dự báo">
    <h4>Vì sao ra tỷ lệ này?</h4>
    {result.summary&&<p>Đoạn cuối video {result.summary.start_second.toFixed(0)}–{result.summary.end_second.toFixed(0)} giây có trung vị <b>{result.summary.median_count} xe</b>.
      {result.summary.motion_known&&e.stopped_share!=null?` Khoảng ${percent(e.stopped_share)} xe có dữ liệu theo dõi đang đứng hoặc nhích chậm.`:' Chưa đủ dữ liệu để kết luận chuyển động của xe.'}</p>}
    {prediction.history&&<p>Lịch sử minh họa: {prediction.history.jam_days}/{prediction.history.matching_days} ngày phù hợp có ùn tắc ở giờ đang xét.</p>}
    <p><b>Bước 1 — Cộng điểm nguy cơ ùn tắc:</b></p>
    <ul>{rows.map(row=><li key={row.label}><b>{row.label}:</b> {percent(row.risk)} × trọng số {percent(row.weight)} = <b>{(row.risk*row.weight*100).toLocaleString('vi-VN',{maximumFractionDigits:2})} điểm %</b>.</li>)}</ul>
    <p>Tổng trước điều chỉnh: <b>{percent(base)}</b>.</p>
    <p><b>Bước 2 — Điều chỉnh:</b> {agreement?'Có ít nhất hai nguồn đạt nguy cơ 60%, nên cộng 8 điểm %.':'Không cộng điểm đồng thuận vì chưa có hai nguồn cùng đạt nguy cơ 60%.'} {beforeLimit<.08||beforeLimit>.92?'Sau đó áp dụng giới hạn 8–92% của bản minh họa.':'Giới hạn 8–92% của bản minh họa không làm thay đổi kết quả này.'}</p>
    {decision.queue_adjustment?.applied&&<p><b>Điều chỉnh hàng chờ:</b> Trong {decision.queue_adjustment.seconds.toFixed(1)} giây cuối, {percent(decision.queue_adjustment.support)} khoảng thời gian một giây có ít nhất 5 xe, vùng xe chiếm từ 20% ảnh, theo dõi được từ 50% xe và ít nhất 70% xe theo dõi đứng/nhích chậm. Hàng chờ phải liên tiếp ít nhất 6 giây và không có dịch chuyển ảnh lớn. Điểm nguy cơ tối thiểu = 90% × tỷ lệ xe chậm × hệ số mốc dự báo (15p: 1; 30p: 0,8; 60p: 0,6) = <b>{percent(decision.queue_adjustment.floor)}</b>. Đây là quy tắc duy trì hàng chờ ngắn hạn, chưa phải xác suất đã hiệu chuẩn.</p>}
    <p><b>Bước 3 — Kết quả:</b> nguy cơ ùn tắc <b>{percent(risk)}</b>.
      {decision.state==='FREE'?<> Khả năng thông thoáng = 100% − {percent(risk)} = <b>{percent(decision.probability)}</b>.</>:<> Vì nguy cơ từ 50% trở lên, kết quả hiển thị là khả năng ùn tắc <b>{percent(decision.probability)}</b>.</>}</p>
    {!result.conditions?.weather.known&&<p>Chưa có dữ liệu thời tiết cho mốc phân tích; thiếu dữ liệu không có nghĩa thời tiết tốt.</p>}
    <p className="micro">Các trọng số và bước điều chỉnh là quy tắc của bản minh họa. Đây chưa phải xác suất đã kiểm chứng ngoài thực tế hoặc độ chính xác của mô hình. Hai tỷ lệ hiển thị được làm tròn một chữ số thập phân; phép tính trên làm tròn hai chữ số.</p>
  </div>;
}
