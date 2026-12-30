import type { Draft, DraftView } from "../shared/types";
import { Card, Chip } from "../shared/ui";
import { SOURCE_TEXT } from "./portfolio";
import { toRows } from "./rows";

/** 말씀하신 문장, 반영하지 못한 말, 칸마다의 반영 결과를 함께 보여 줍니다. */
export function Understood({
  view,
  busy = false,
  onRemove,
}: {
  view: DraftView;
  busy?: boolean;
  onRemove?: (text: string) => void; // 없으면 빼기 버튼을 보여 주지 않습니다
}) {
  const { draft } = view;
  return (
    <Card title="이렇게 이해했어요">
      {draft.confirm_text && <p>{draft.confirm_text}</p>}
      <Unmet view={view} />
      <div className="scroll">
        <table className="understood">
          <thead>
            <tr>
              <th>항목</th>
              <th>반영한 내용</th>
              <th>근거</th>
            </tr>
          </thead>
          <tbody>
            {toRows(view).map((r) => (
              <tr key={r.label + r.value}>
                <td>{r.label}</td>
                <td>
                  {r.value}
                  {r.remove && onRemove && (
                    <button
                      type="button"
                      className="chip"
                      disabled={busy}
                      aria-label={`${r.value} 빼기`}
                      onClick={() => onRemove(r.remove!)}
                    >
                      빼기
                    </button>
                  )}
                </td>
                <td>
                  {r.quote ? (
                    `“${r.quote}”`
                  ) : (
                    <small>
                      {r.source === "기본값"
                        ? "말씀하지 않아 기본값으로 정했어요"
                        : SOURCE_TEXT[r.source]}
                    </small>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  );
}

function Unmet({ view }: { view: DraftView }) {
  // "확인" 단계는 질문으로 나옵니다
  const issues = view.draft.issues.filter((i) => i.level !== "확인");
  if (issues.length + view.notices.length === 0) return null;
  return (
    <ul className="issues">
      {view.notices.map((n) => (
        <li key={n}>
          <Chip strong>반영 못 함</Chip>
          <span>{n}</span>
        </li>
      ))}
      {issues.map((issue, i) => (
        <li key={i}>
          <Chip strong>{LEVEL_TEXT[issue.level]}</Chip>
          <span>
            {issue.quote && <>“{issue.quote}” — </>}
            {issue.message}
          </span>
        </li>
      ))}
    </ul>
  );
}

const LEVEL_TEXT: Record<Draft["issues"][number]["level"], string> = {
  차단: "반영 못 함",
  조정: "맞춤",
  확인: "확인",
  경고: "주의",
};
