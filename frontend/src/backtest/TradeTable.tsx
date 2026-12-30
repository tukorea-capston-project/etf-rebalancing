import { day, won } from "../shared/format";
import type { Report, Trade } from "../shared/types";
import { REASON } from "./reason";

export function TradeTable({
  trades,
  report,
}: {
  trades: Trade[];
  report: Report;
}) {
  return (
    <div className="scroll">
      <table className="trades">
        <thead>
          <tr>
            <th>주문일</th>
            <th>종류</th>
            <th>ETF</th>
            <th>내용</th>
            <th>가격</th>
            <th>금액</th>
          </tr>
        </thead>
        <tbody>
          {trades.map((t, i) => (
            <tr key={i}>
              <td className="date">{day(t.day)}</td>
              <td>{REASON[t.reason] ?? t.reason}</td>
              <td>{report.names[t.code] ?? t.code}</td>
              <td>
                {t.quantity > 0 ? "매수" : "매도"}{" "}
                {Math.abs(t.quantity).toLocaleString("ko-KR")}주
              </td>
              <td>{won(t.price)}</td>
              <td>{won(Math.abs(t.quantity) * t.price)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
