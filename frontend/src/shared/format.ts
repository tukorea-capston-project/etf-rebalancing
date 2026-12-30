export function won(value: number): string {
  return `${Math.round(value).toLocaleString("ko-KR")}원`;
}

/** 비율(0.0703)을 "7.0%"로 바꿉니다. 값이 없으면 줄표를 씁니다. */
export function percent(value: number | null, digits = 1): string {
  if (value === null) return "–";
  const text = (value * 100).toFixed(digits);
  // -0.0%로 보이지 않게 합니다
  return `${Number(text) === 0 ? (0).toFixed(digits) : text}%`;
}

export function signedPercent(value: number, digits = 1): string {
  const text = percent(value, digits);
  return value > 0 && !text.startsWith("0.0") ? `+${text}` : text;
}

export function day(iso: string): string {
  return iso.replaceAll("-", ".");
}

/** 서버가 준 시각을 한국 시각으로 보여 줍니다. */
export function moment(iso: string): string {
  const parts = new Intl.DateTimeFormat("sv-SE", {
    timeZone: "Asia/Seoul",
    dateStyle: "short",
    timeStyle: "short",
  }).format(new Date(iso));
  return day(parts);
}

/** min과 max 사이에서 눈금으로 쓰기 좋은 값(1·2·5 × 10ⁿ 간격)을 고릅니다. */
export function ticks(min: number, max: number, count = 5): number[] {
  if (max <= min) return [min];
  const rough = (max - min) / count;
  const power = 10 ** Math.floor(Math.log10(rough));
  const step = [1, 2, 5, 10].map((m) => m * power).find((s) => s >= rough)!;
  const first = Math.ceil(min / step - 1e-9);
  const last = Math.floor(max / step + 1e-9);
  return Array.from({ length: last - first + 1 }, (_, i) =>
    Number(((first + i) * step).toFixed(10)),
  );
}
