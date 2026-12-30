// 색은 순위가 아니라 묶음을 따라갑니다. 같은 묶음이면 ETF가 바뀌어도 같은 색입니다.
const SLOTS = 8;
export const CASH = "현금";

/** 처음 나온 순서대로 묶음에 색 번호를 줍니다. 묶음은 최대 10개라 남는 묶음은 회색입니다. */
export function colorOf(group: string, order: string[]): string {
  if (group === CASH) return "var(--cash)";
  const index = order.indexOf(group);
  return index >= 0 && index < SLOTS
    ? `var(--series-${index + 1})`
    : "var(--cash)";
}
