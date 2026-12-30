import { CASH } from "../shared/colors";
import type { Draft, Group, SlotSource } from "../shared/types";

export interface Block {
  key: string;
  name: string;
  group: string;
  percent: number;
  source: string;
}

export const SOURCE_TEXT: Record<SlotSource, string> = {
  사용자발화: "말씀하신 것",
  질문답변: "답하신 것",
  생성: "계산한 것",
  기본값: "기본값",
};

export function groupLabel(g: Group): string {
  return [g.region, g.asset_class, g.sector].filter(Boolean).join(" ");
}

/** 묶음·종목과 비중이 각각 어디서 왔는지 씁니다. */
function sourceOf(draft: Draft, h: Draft["holdings"][number]): string {
  if (h.source === "사용자비중") return "종목·비중: 말씀하신 것";
  if (h.source === "사용자종목") return "종목: 말씀하신 것 · 비중: 계산한 것";
  if (h.source === "묶음비중") return "종목: 계산한 것 · 비중: 말씀하신 것";
  if (h.source === "순위선정") {
    const ranked = draft.construction?.ranked ?? [];
    const rank = ranked.findIndex((r) => r.etf_code === h.etf_code);
    return rank < 0
      ? "종목: 순위로 고른 것 · 비중: 계산한 것"
      : `종목: 순위 ${rank + 1}위 (${ranked[rank].value}) · 비중: 계산한 것`;
  }
  const label = groupLabel(h.group);
  const slot = draft.slots.groups.find((g) => groupLabel(g.group) === label);
  // 초안의 칸에 없는 묶음은 비중 제약을 맞추려고 시스템이 더한 것입니다
  const group = SOURCE_TEXT[slot?.source ?? "생성"];
  return `묶음: ${group} · 비중: 계산한 것`;
}

/** 포트폴리오를 큰 블록이 아래로 가게 정렬합니다. 현금은 맨 위에 둡니다. */
export function toBlocks(draft: Draft): Block[] {
  const blocks = draft.holdings
    .map((h) => ({
      key: h.etf_code,
      name: h.name,
      group: groupLabel(h.group),
      percent: h.percent,
      source: sourceOf(draft, h),
    }))
    .sort((a, b) => b.percent - a.percent);
  if (draft.cash_percent > 0) {
    blocks.push({
      key: "cash",
      name: CASH,
      group: CASH,
      percent: draft.cash_percent,
      source: SOURCE_TEXT[draft.slots.cash_percent.source],
    });
  }
  return blocks;
}

export function groupOrder(draft: Draft): string[] {
  return [...new Set(draft.holdings.map((h) => groupLabel(h.group)))];
}
