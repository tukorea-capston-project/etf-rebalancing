import {
  type ReactNode,
  useCallback,
  useEffect,
  useMemo,
  useState,
} from "react";
import "./App.css";
import { AuthPage } from "./auth/AuthPage";
import { BacktestPage } from "./backtest/BacktestPage";
import { Shell } from "./layout/Shell";
import { AccountPage } from "./operation/AccountPage";
import { ComponentsPage } from "./operation/ComponentsPage";
import { DashboardPage, OrdersPage } from "./operation/LivePages";
import { SafetyPage } from "./operation/SafetyPage";
import { StartPage } from "./operation/StartPage";
import { RegimePage } from "./regime/RegimePage";
import { api, ApiError, messageOf, SIGNED_OUT } from "./shared/api";
import { MarketContext } from "./shared/market";
import { OperationContext } from "./shared/operation";
import { goTo, useRoute } from "./shared/route";
import type { MarketStatus, OperationView, User } from "./shared/types";
import { Loading } from "./shared/ui";
import { DraftPage } from "./strategy/DraftPage";
import { NewPage } from "./strategy/NewPage";
import { StrategiesPage } from "./strategy/StrategiesPage";

function pageOf([page, id, tab]: string[]): ReactNode {
  switch (page) {
    case "drafts":
      return id ? <DraftPage key={id} id={id} tab={tab} /> : <NewPage />;
    case "backtests":
      return <BacktestPage key={id} id={Number(id)} />;
    case "strategies":
      return <StrategiesPage />;
    case "start":
      return <StartPage />;
    case "dashboard":
      return <DashboardPage />;
    case "orders":
      return <OrdersPage />;
    case "holdings":
      return <ComponentsPage />;
    case "safety":
      return <SafetyPage />;
    case "regime":
      return <RegimePage />;
    case "account":
      return <AccountPage />;
    default:
      return <NewPage />;
  }
}

function App() {
  const route = useRoute();
  // undefined는 로그인했는지 아직 모르는 상태입니다
  const [user, setUser] = useState<User | null | undefined>(undefined);
  const [error, setError] = useState<string | null>(null);
  const [market, setMarket] = useState<MarketStatus | null>(null);
  const [marketError, setMarketError] = useState<string | null>(null);
  const [operation, setOperation] = useState<OperationView | null>(null);
  const [operationError, setOperationError] = useState<string | null>(null);
  const email = user?.email;
  const page = route[0];

  const reload = useCallback(
    () =>
      api.operation().then(
        (found) => {
          setOperation(found);
          setOperationError(null);
        },
        (e: unknown) => setOperationError(messageOf(e)),
      ),
    [],
  );
  const operationState = useMemo(
    () => ({ operation, error: operationError, setOperation, reload }),
    [operation, operationError, reload],
  );

  useEffect(() => {
    const onSignedOut = () => setUser(null);
    window.addEventListener(SIGNED_OUT, onSignedOut);
    api.me().then(setUser, (e: unknown) => {
      if (!(e instanceof ApiError && e.status === 401)) setError(messageOf(e));
    });
    return () => window.removeEventListener(SIGNED_OUT, onSignedOut);
  }, []);

  useEffect(() => {
    if (!email) return;
    api.market().then(
      (m) => {
        setMarket(m);
        setMarketError(null);
      },
      (e: unknown) => setMarketError(messageOf(e)),
    );
  }, [email]);

  // 워커가 상태를 바꾸므로 화면을 옮길 때마다 다시 읽습니다
  useEffect(() => {
    if (email) void reload();
  }, [email, page, reload]);

  if (user === undefined)
    return (
      <main className="content">
        <Loading error={error} />
      </main>
    );
  if (user === null)
    return (
      <AuthPage
        key={page}
        signUp={page === "signup"}
        onSignedIn={(u) => {
          setUser(u);
          if (page === "login" || page === "signup") goTo("new");
        }}
      />
    );
  return (
    <Shell
      page={page === "login" || page === "signup" ? "new" : page}
      user={user}
      market={market}
      marketError={marketError}
      operation={operation}
      onLogOut={() =>
        api.logOut().then(
          () => {
            setUser(null);
            setOperation(null);
            goTo("login");
          },
          (e: unknown) => setMarketError(messageOf(e)),
        )
      }
    >
      <MarketContext value={market}>
        <OperationContext value={operationState}>
          {pageOf(route)}
        </OperationContext>
      </MarketContext>
    </Shell>
  );
}

export default App;
