import { createContext, useContext } from "react";
import type { MarketStatus } from "./types";

/** 지금 쓰는 시세의 상태. 아직 읽지 못했으면 null입니다. */
export const MarketContext = createContext<MarketStatus | null>(null);

export const useMarket = () => useContext(MarketContext);
