import type { Amounts, Cycle, Draft, RebalanceRule } from "../shared/types";

/** 화면에서 고치는 값. 지금 방식에 쓰지 않는 칸도 바꾸는 동안 기억해 둡니다. */
export interface ConditionForm {
  condition: RebalanceRule["condition"];
  cycle: Cycle;
  day: number;
  startMonth: number;
  bandAbs: number; // %p
  bandRel: number; // %
  capital: number;
  monthly: number; // 0이면 적립하지 않습니다
  monthlyDay: number;
}

const round = (value: number) => Math.round(value * 100) / 100;

export function toForm({ slots }: Draft): ConditionForm {
  const rule = slots.rebalance?.value;
  return {
    condition: rule?.condition ?? "밴드",
    cycle: rule?.cycle ?? "분기",
    day: rule?.day ?? 1,
    startMonth: rule?.start_month ?? 1,
    bandAbs: round((rule?.band?.abs ?? 0.05) * 100),
    bandRel: round((rule?.band?.rel ?? 0.25) * 100),
    capital: slots.capital_krw?.value ?? 0,
    monthly: slots.monthly_contribution_krw?.value ?? 0,
    monthlyDay: slots.monthly_contribution_day?.value ?? 1,
  };
}

/** 지금 방식에 쓰는 값만 담아 서버 형식으로 바꿉니다. */
export function toRequest(f: ConditionForm): [Amounts, RebalanceRule] {
  const usesCycle = f.condition !== "밴드";
  return [
    {
      capital_krw: f.capital,
      monthly_contribution_krw: f.monthly || null,
      monthly_contribution_day: f.monthly ? f.monthlyDay : null,
    },
    {
      condition: f.condition,
      cycle: usesCycle ? f.cycle : null,
      day: usesCycle ? f.day : null,
      start_month: usesCycle && f.cycle !== "월" ? f.startMonth : null,
      band:
        f.condition === "주기"
          ? null
          : { abs: f.bandAbs / 100, rel: f.bandRel / 100 },
    },
  ];
}
