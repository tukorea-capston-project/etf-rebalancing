import { Card } from "../shared/ui";

export function PendingPage() {
  return (
    <Card title="구성종목 보기">
      <p className="notice">
        아직 연결되지 않았어요. ETF 구성종목 데이터를 수집하는 기능이 먼저
        필요해요.
      </p>
      <p>이 화면에서 볼 수 있게 될 것</p>
      <ul className="plain">
        <li>보유 ETF가 실제로 담고 있는 종목의 그래프</li>
        <li>평가액 중 종목별로 실제로 들어간 비중</li>
      </ul>
    </Card>
  );
}
