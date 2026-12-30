import { api } from "../shared/api";
import type { Job, StrategySummary } from "../shared/types";

/** 가장 최근에 승인한 백테스트의 번호. 승인한 것이 없으면 null입니다. */
export function latestApproved(list: StrategySummary[]): number | null {
  const approved = list
    .flatMap((s) => (s.backtest?.approved_at ? [s.backtest] : []))
    .sort((a, b) => b.approved_at!.localeCompare(a.approved_at!));
  return approved[0]?.id ?? null;
}

export async function loadPreview(): Promise<{ job: Job | null }> {
  const id = latestApproved(await api.strategies());
  return { job: id === null ? null : await api.backtest(id) };
}
