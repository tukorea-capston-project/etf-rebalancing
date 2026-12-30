import { createContext, useContext } from "react";
import type { Mode, OperationView } from "./types";

interface OperationState {
  operation: OperationView | null; // 아직 읽지 못했으면 null
  error: string | null;
  setOperation: (operation: OperationView) => void;
  reload: () => Promise<void>;
}

/** 내 운용 상태. 위쪽 막대와 운용 화면들이 함께 씁니다. */
export const OperationContext = createContext<OperationState>({
  operation: null,
  error: null,
  setOperation: () => {},
  reload: async () => {},
});

export const useOperation = () => useContext(OperationContext);

export const MODE: Record<Mode, string> = { mock: "모의", real: "실전" };

export const HALT: Record<string, string> = {
  이상감지: "이상 감지",
  긴급중지: "긴급 중지",
  서버스위치: "서버 스위치",
};
