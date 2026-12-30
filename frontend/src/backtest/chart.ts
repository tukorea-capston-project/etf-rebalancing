import { ticks } from "../shared/format";

export type Point = [day: string, value: number];

export interface Size {
  width: number;
  height: number;
  left: number;
  right: number;
  top: number;
  bottom: number;
}

const MONTH_STEPS = [1, 2, 3, 6, 12, 24, 60, 120];
const LABEL_WIDTH = 64;

/**
 * 선 차트의 좌표를 계산합니다. zero면 세로축이 0을 포함합니다.
 * 짧은 기간은 달로, 긴 기간은 해로 가로 눈금을 매깁니다.
 */
export function layout(
  points: Point[],
  size: Size,
  zero = true,
  other: number[] = [], // 같은 날짜에 함께 그릴 두 번째 선의 값
) {
  const times = points.map((p) => Date.parse(p[0]));
  const values = points.map((p) => p[1]);
  const [t0, t1] = [times[0], times[times.length - 1]];
  const all = [...values, ...other];
  const lowest = Math.min(...all, ...(zero ? [0] : []));
  const highest = Math.max(...all, ...(zero ? [0] : []));
  // 값이 모두 같아도 축이 한 점으로 줄어들지 않게 합니다
  const span = highest - lowest || Math.abs(highest) || 0.01;
  const room = span * 0.04;
  const low = zero && lowest === 0 ? 0 : lowest - room;
  const high = highest + room;
  const innerWidth = size.width - size.left - size.right;
  const innerHeight = size.height - size.top - size.bottom;
  const x = (t: number) => size.left + ((t - t0) / (t1 - t0 || 1)) * innerWidth;
  const y = (v: number) => size.top + ((high - v) / (high - low)) * innerHeight;
  const pathOf = (line: number[]) =>
    line
      .map(
        (v, i) =>
          `${i ? "L" : "M"}${x(times[i]).toFixed(1)},${y(v).toFixed(1)}`,
      )
      .join("");
  return {
    xs: times.map(x),
    ys: values.map(y),
    path: pathOf(values),
    otherYs: other.map(y),
    otherPath: pathOf(other),
    yTicks: ticks(low, high).map((value) => ({ value, y: y(value) })),
    xTicks: monthTicks(t0, t1, innerWidth / LABEL_WIDTH).map((tick) => ({
      label: tick.label,
      x: x(tick.time),
    })),
  };
}

function monthTicks(t0: number, t1: number, most: number) {
  const first = new Date(t0);
  const last = new Date(t1);
  const from = first.getUTCFullYear() * 12 + first.getUTCMonth() + 1;
  const to = last.getUTCFullYear() * 12 + last.getUTCMonth();
  const step =
    MONTH_STEPS.find((s) => (to - from + 1) / s <= most) ?? MONTH_STEPS.at(-1)!;
  const found: { label: string; time: number }[] = [];
  for (let m = Math.ceil(from / step) * step; m <= to; m += step) {
    const [year, month] = [Math.floor(m / 12), m % 12];
    found.push({
      label:
        step % 12 === 0
          ? `${year}`
          : `${year}.${String(month + 1).padStart(2, "0")}`,
      time: Date.UTC(year, month, 1),
    });
  }
  return found;
}

/** 가로 위치에서 가장 가까운 점의 번호. */
export function nearest(xs: number[], x: number): number {
  let best = 0;
  for (let i = 1; i < xs.length; i++) {
    if (Math.abs(xs[i] - x) < Math.abs(xs[best] - x)) best = i;
  }
  return best;
}
