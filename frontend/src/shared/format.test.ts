import { expect, test } from "vitest";
import { colorOf } from "./colors";
import { percent, signedPercent, ticks, won } from "./format";

test("금액과 비율을 읽기 좋게 바꾼다", () => {
  expect(won(1000000.4)).toBe("1,000,000원");
  expect(percent(0.0703)).toBe("7.0%");
  expect(percent(null)).toBe("–");
  expect(percent(-0.0001)).toBe("0.0%");
  expect(signedPercent(0.5)).toBe("+50.0%");
  expect(signedPercent(-0.071)).toBe("-7.1%");
  expect(signedPercent(0)).toBe("0.0%");
});

test("눈금은 1·2·5 간격이고 범위 안에 있다", () => {
  expect(ticks(-0.02, 0.51)).toEqual([0, 0.2, 0.4]);
  expect(ticks(0, 1)).toEqual([0, 0.2, 0.4, 0.6, 0.8, 1]);
});

test("색은 묶음을 따라가고 현금과 아홉 번째부터는 회색이다", () => {
  const order = Array.from({ length: 9 }, (_, i) => `묶음${i}`);
  expect(colorOf("묶음1", order)).toBe("var(--series-2)");
  expect(colorOf("묶음8", order)).toBe("var(--cash)");
  expect(colorOf("현금", order)).toBe("var(--cash)");
});
