import { expect, test } from "vitest";
import { layout, nearest, type Point } from "./chart";

const size = {
  width: 420,
  height: 100,
  left: 10,
  right: 10,
  top: 0,
  bottom: 0,
};

test("첫날은 왼쪽 끝, 마지막 날은 오른쪽 끝, 최고점은 맨 위 가까이 놓인다", () => {
  const points: Point[] = [
    ["2023-01-01", 0],
    ["2024-01-01", 0.5],
    ["2025-01-01", 0.25],
  ];
  const plot = layout(points, size);
  expect(plot.xs[0]).toBe(10);
  expect(plot.xs[2]).toBe(410);
  // 최고점이 맨 위에 붙지 않게 조금 띄웁니다
  expect(plot.ys[1]).toBeGreaterThan(0);
  expect(plot.ys[1]).toBeLessThan(5);
  expect(plot.xTicks.at(-1)).toEqual({ label: "2025.01", x: 410 });
  expect(nearest(plot.xs, 208)).toBe(1);
});

test("가로 눈금은 짧은 기간이면 달, 긴 기간이면 해로 매긴다", () => {
  const labels = (from: string, to: string) =>
    layout(
      [
        [from, 0],
        [to, 0.1],
      ],
      size,
    ).xTicks.map((t) => t.label);
  expect(labels("2024-01-15", "2024-06-20")).toEqual([
    "2024.02",
    "2024.03",
    "2024.04",
    "2024.05",
    "2024.06",
  ]);
  expect(
    labels("2012-01-02", "2026-12-24").every((x) => /^\d{4}$/.test(x)),
  ).toBe(true);
});

test("평가액 차트는 0을 넣지 않아 움직임이 보인다", () => {
  const points: Point[] = [
    ["2024-01-01", 10_000_000],
    ["2024-06-01", 11_000_000],
  ];
  const lowest = (zero: boolean) => layout(points, size, zero).yTicks[0].value;
  expect(lowest(true)).toBe(0);
  expect(lowest(false)).toBe(10_000_000);
});

test("조금 떨어졌다고 세로축이 아래로 크게 늘어나지 않는다", () => {
  const points: Point[] = [
    ["2012-01-01", -0.05],
    ["2026-01-01", 3.6],
  ];
  expect(layout(points, size).yTicks[0].value).toBe(0);
});
