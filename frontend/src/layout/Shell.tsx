import { type ReactNode, useState } from "react";
import { day } from "../shared/format";
import { MODE } from "../shared/operation";
import type { MarketStatus, OperationView, User } from "../shared/types";
import { Chip, ErrorText } from "../shared/ui";

const MENU = [
  {
    title: "운용",
    items: [
      ["dashboard", "운용 대시보드"],
      ["orders", "리밸런싱·주문 기록"],
      ["holdings", "구성종목 보기"],
      ["safety", "안전장치"],
    ],
  },
  {
    title: "전략",
    items: [
      ["new", "새 전략 만들기"],
      ["strategies", "내 전략·백테스트"],
      ["start", "운용 시작·변경·종료"],
    ],
  },
  { title: "거시판단", items: [["regime", "국면·전환 이력"]] },
  { title: "계정", items: [["account", "모드·KIS 자격 증명"]] },
] as const;

// 메뉴에 없는 화면이 어느 메뉴에 속하는지
const PARENT: Record<string, string> = {
  drafts: "new",
  backtests: "strategies",
};

interface Props {
  page: string;
  user: User;
  market: MarketStatus | null;
  marketError: string | null;
  operation: OperationView | null;
  onLogOut: () => void;
  children: ReactNode;
}

export function Shell(props: Props) {
  const { page, user, market, marketError, operation, onLogOut } = props;
  const [open, setOpen] = useState(false);
  const active = PARENT[page] ?? page;
  const section = MENU.find((s) => s.items.some(([id]) => id === active));
  const label = section?.items.find(([id]) => id === active)?.[1];

  return (
    <div className="shell">
      <aside className="sidebar" data-open={open}>
        <p className="user">{user.email.split("@")[0]}</p>
        <nav aria-label="메뉴" onClick={() => setOpen(false)}>
          {MENU.map((s) => (
            <div key={s.title}>
              <p>{s.title}</p>
              {s.items.map(([id, text]) => (
                <a
                  key={id}
                  href={`#${id}`}
                  aria-current={id === active ? "page" : undefined}
                >
                  {text}
                </a>
              ))}
            </div>
          ))}
          <button type="button" onClick={onLogOut}>
            로그아웃
          </button>
        </nav>
      </aside>
      <div className="main">
        <header className="topbar">
          <button
            type="button"
            className="menu"
            aria-expanded={open}
            onClick={() => setOpen(!open)}
          >
            메뉴
          </button>
          <p>{section && `${section.title} / ${label}`}</p>
          {market && <small>시세 {day(market.as_of)} 기준</small>}
          {operation && (
            <span className="mode">
              {operation.halt_reason && (
                <a href="#safety" className="chip danger">
                  자동 주문 멈춤
                </a>
              )}
              <a href="#account">
                <Chip strong={operation.mode === "real"}>
                  {MODE[operation.mode]}투자
                </Chip>
              </a>
            </span>
          )}
        </header>
        {market?.sample && (
          <p className="banner">
            가상 시세로 계산한 결과예요. 실제 종목의 수익률이 아니에요.
          </p>
        )}
        <main className="content">
          <ErrorText>{marketError}</ErrorText>
          {props.children}
        </main>
      </div>
    </div>
  );
}
