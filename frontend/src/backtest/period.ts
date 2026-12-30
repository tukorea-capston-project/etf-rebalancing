import { day } from "../shared/format";
import type { MarketStatus, Period } from "../shared/types";

/** 고를 수 있는 범위. from은 옛 서버의 응답에는 없을 수 있습니다. */
export interface Range {
  from?: string;
  to: string;
}

export const ALL = "전체";
const YEARS = [1, 3, 5, 10];

export function rangeOf(market: MarketStatus): Range {
  return { from: market.backtest_from, to: market.as_of };
}

export function yearsBefore(iso: string, years: number): string {
  const [y, m, d] = iso.split("-").map(Number);
  const last = new Date(Date.UTC(y - years, m, 0)).getUTCDate();
  // 2월 29일의 1년 전은 2월 28일입니다
  return new Date(Date.UTC(y - years, m - 1, Math.min(d, last)))
    .toISOString()
    .slice(0, 10);
}

/** 버튼으로 고르는 기간. 범위에 들어가는 것만 보여 줍니다. */
export function presets(range: Range): { label: string; period: Period }[] {
  const { from, to } = range;
  if (!from) return [];
  return [
    ...YEARS.map((n) => ({
      label: `최근 ${n}년`,
      period: { start: yearsBefore(to, n), end: to },
    })).filter((p) => p.period.start > from),
    { label: ALL, period: { start: from, end: to } },
  ];
}

export function samePeriod(a: Period, b: Period): boolean {
  return a.start === b.start && a.end === b.end;
}

/** 이 기간으로 돌릴 수 없는 이유. 돌릴 수 있으면 null입니다. */
export function problemOf(period: Period, range: Range): string | null {
  const { start, end } = period;
  if (!start || !end) return "시작일과 종료일을 모두 정해 주세요.";
  if (start >= end) return "시작일을 종료일보다 앞으로 정해 주세요.";
  if (end > range.to) return `시세가 ${day(range.to)}까지만 있어요.`;
  if (range.from && start < range.from)
    return `${day(range.from)}부터 고를 수 있어요. 종목을 고르는 데 그 앞 2년의 시세를 쓰기 때문이에요.`;
  return null;
}

/** "3년 2개월". 한 달이 안 되면 날수로 씁니다. */
export function lengthOf({ start, end }: Period): string {
  const days = Math.round((Date.parse(end) - Date.parse(start)) / 86_400_000);
  const months = Math.round(days / 30.4375);
  if (months < 1) return `${days}일`;
  const [years, rest] = [Math.floor(months / 12), months % 12];
  return [years && `${years}년`, rest && `${rest}개월`]
    .filter(Boolean)
    .join(" ");
}

export function isUnderAYear({ start, end }: Period): boolean {
  return Date.parse(end) - Date.parse(start) < 365 * 86_400_000;
}
