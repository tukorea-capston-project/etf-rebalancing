import { expect, test } from "vitest";
import {
  isUnderAYear,
  lengthOf,
  presets,
  problemOf,
  yearsBefore,
} from "./period";

const range = { from: "2020-01-02", to: "2026-12-24" };

test("범위에 들어가는 기간만 버튼으로 보여 준다", () => {
  expect(presets(range).map((p) => p.label)).toEqual([
    "최근 1년",
    "최근 3년",
    "최근 5년",
    "전체",
  ]);
  expect(presets(range)[1].period).toEqual({
    start: "2023-12-24",
    end: "2026-12-24",
  });
  expect(presets({ to: range.to })).toEqual([]);
});

test("2월 29일의 1년 전은 2월 28일이다", () => {
  expect(yearsBefore("2024-02-29", 1)).toBe("2023-02-28");
  expect(yearsBefore("2024-02-29", 4)).toBe("2020-02-29");
});

test("돌릴 수 없는 기간은 이유를 알려 준다", () => {
  const problem = (start: string, end: string) =>
    problemOf({ start, end }, range);
  expect(problem("2021-01-04", "2024-01-04")).toBeNull();
  expect(problem("", "2024-01-04")).toContain("모두");
  expect(problem("2024-01-04", "2024-01-04")).toContain("앞으로");
  expect(problem("2018-01-04", "2024-01-04")).toContain("2020.01.02부터");
  expect(problem("2021-01-04", "2027-01-04")).toContain("2026.12.24까지");
});

test("기간의 길이를 읽기 쉽게 쓴다", () => {
  expect(lengthOf({ start: "2021-01-04", end: "2024-03-04" })).toBe(
    "3년 2개월",
  );
  expect(lengthOf({ start: "2024-01-04", end: "2024-01-14" })).toBe("10일");
  expect(isUnderAYear({ start: "2024-01-04", end: "2024-12-04" })).toBe(true);
  expect(isUnderAYear({ start: "2024-01-04", end: "2025-01-04" })).toBe(false);
});
