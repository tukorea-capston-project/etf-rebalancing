import { won } from "../shared/format";
import type { DraftView, Group, Size, SlotSource } from "../shared/types";
import { groupLabel } from "./portfolio";

/** 말씀하신 것 하나와 그것을 어떻게 반영했는지. */
export interface Row {
  label: string;
  value: string;
  source: SlotSource;
  quote: string | null;
  remove?: string; // 이 줄을 빼려면 보낼 문장
}

const labelOf = (g: { asset_class: string | null; region: string | null }) =>
  [g.region, g.asset_class].filter(Boolean).join(" ");

/** 말씀하신 비중. 숫자가 없으면 "위주", "조금"을 그대로 보여 줍니다. */
const weightOf = (x: { percent?: number | null; size?: Size | null }) =>
  x.percent != null ? ` ${x.percent}%` : x.size ? ` ${x.size}` : "";

/** 초안의 칸을 표로 바꿉니다. 말한 것을 먼저, 말하지 않아 정한 것을 뒤에 둡니다. */
export function toRows({ draft, rebalance_text }: DraftView): Row[] {
  const s = draft.slots;
  const rows: Row[] = [];
  const add = (
    label: string,
    value: string,
    from: { source: SlotSource; quote: string | null },
    remove?: string,
  ) =>
    rows.push({ label, value, source: from.source, quote: from.quote, remove });
  const held = new Set(draft.holdings.map((h) => groupLabel(h.group)));
  const names = Object.fromEntries(
    draft.holdings.map((h) => [h.etf_code, h.name]),
  );
  // 아직 만들기 전이면, 순위로 고른 ETF가 대신할 기본 묶음은 보여 주지 않습니다
  const scope = s.ranking?.value.scope;
  const isHeld = (g: Group) =>
    held.size > 0
      ? held.has(groupLabel(g))
      : !scope || (scope === "섹터" && g.asset_class !== "주식");

  if (s.goal) add("목적", s.goal.value, s.goal);
  if (s.horizon_months)
    add("기간", `${s.horizon_months.value}개월 뒤에 쓸 돈`, s.horizon_months);
  if (s.capital_krw)
    add("초기 투자금", won(s.capital_krw.value), s.capital_krw);
  if (s.monthly_contribution_krw)
    add(
      "매월 적립금",
      won(s.monthly_contribution_krw.value),
      s.monthly_contribution_krw,
    );
  if (s.ranking) {
    const c = draft.construction;
    const picked = c?.ranked?.map((r) => `${names[r.etf_code]}(${r.value})`);
    add(
      "순위로 고르기",
      c?.ranking_text
        ? `${c.ranking_text}: ${picked?.join(", ")}`
        : "순위대로 ETF를 골라요",
      s.ranking,
    );
  }
  if (s.risk) {
    const chosen = s.asset_classes
      .filter((a) => a.source === "질문답변")
      .map((a) => `${a.asset_class} ${a.percent}%`);
    add("성향", chosen.join(" · ") || "비중을 여쭤볼게요", s.risk);
  }
  for (const a of s.asset_classes)
    if (a.source !== "질문답변")
      add("자산군 비중", `${a.asset_class}${weightOf(a)}`, a);
  for (const e of s.etfs)
    add(
      e.action === "제외" ? "뺄 ETF" : "담을 ETF",
      `${e.name}${weightOf(e)}`,
      e,
    );
  for (const g of s.groups)
    if (g.source === "사용자발화" && g.quote && g.action === "포함")
      add("담을 묶음", `${groupLabel(g.group)}${weightOf(g)}`, g);
  if (s.main_areas?.length)
    add("위주로 담을 범위", s.main_areas.map(labelOf).join(", "), {
      source: "사용자발화",
      quote: null,
    });
  for (const area of s.excluded_areas ?? [])
    add("뺀 범위", labelOf(area), { source: "사용자발화", quote: null });
  if (s.cash_percent.source !== "기본값")
    add("현금", `${s.cash_percent.value}%`, s.cash_percent);
  if (s.rebalance && rebalance_text)
    add("리밸런싱", rebalance_text, s.rebalance);

  const defaults = s.groups.filter(
    (g) => g.source === "기본값" && g.action === "포함" && isHeld(g.group),
  );
  for (const g of defaults)
    add(
      "기본 묶음",
      groupLabel(g.group),
      g,
      draft.holdings.length > 1 ? `${labelOf(g.group)} 빼줘` : undefined,
    );
  if (s.cash_percent.source === "기본값")
    add("현금", `${s.cash_percent.value}%`, s.cash_percent);
  return rows;
}
