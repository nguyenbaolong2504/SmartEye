// Project thresholds selected from the supplied specification; not a probability.
export function congestionIndex(speed: number | undefined, free: number | undefined) {
  if (speed == null || free == null || !Number.isFinite(speed) || !Number.isFinite(free) || speed < 0 || free <= 0) return null;
  const ci = speed === 0 ? Infinity : Math.max(0, free / speed - 1);
  return {ci, state: ci < .25 ? 'FREE' : ci < .75 ? 'SLOW' : 'JAM',
    label: ci < .25 ? 'Thông thoáng' : ci < .75 ? 'Đông, di chuyển chậm' : 'Ùn tắc',
    explanation: ci < .25 ? 'Thời gian di chuyển tăng dưới 25% so với thông thoáng.' : ci < .75 ? 'Thời gian di chuyển tăng từ 25% đến dưới 75% so với thông thoáng.' : 'Thời gian di chuyển tăng ít nhất 75% so với thông thoáng.'};
}
