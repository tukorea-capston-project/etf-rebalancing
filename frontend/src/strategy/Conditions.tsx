import { useState } from "react";
import { api } from "../shared/api";
import { useAction } from "../shared/hooks";
import type { Draft, DraftView } from "../shared/types";
import { Card, ErrorText, Segments } from "../shared/ui";
import { type ConditionForm, toForm, toRequest } from "./conditionForm";

export function Conditions({
  draft,
  onSaved,
}: {
  draft: Draft;
  onSaved: (view: DraftView) => void;
}) {
  const [form, setForm] = useState(() => toForm(draft));
  const { busy, error, run } = useAction();
  const set = (changed: Partial<ConditionForm>) =>
    setForm((f) => ({ ...f, ...changed }));
  const usesCycle = form.condition !== "밴드";
  const usesBand = form.condition !== "주기";

  return (
    <form
      className="stacked"
      onSubmit={(e) => {
        e.preventDefault();
        void run(async () =>
          onSaved(await api.setConditions(draft.draft_id, ...toRequest(form))),
        );
      }}
    >
      <fieldset className="columns even" disabled={draft.status === "확정"}>
        <Card title="리밸런싱 조건">
          <Segments
            label="방식"
            options={[
              { value: "주기", label: "주기" },
              { value: "밴드", label: "비중 이탈 밴드" },
              { value: "혼합", label: "둘 다" },
            ]}
            value={form.condition}
            onChange={(condition) => set({ condition })}
          />
          {usesCycle && (
            <>
              <Segments
                label="주기"
                options={(["월", "분기", "반기", "연"] as const).map((c) => ({
                  value: c,
                  label: c,
                }))}
                value={form.cycle}
                onChange={(cycle) => set({ cycle })}
              />
              <div className="fields">
                <NumberField
                  label="일자"
                  value={form.day}
                  min={1}
                  max={31}
                  onChange={(day) => set({ day })}
                />
                {form.cycle !== "월" && (
                  <NumberField
                    label="시작 월"
                    value={form.startMonth}
                    min={1}
                    max={12}
                    onChange={(startMonth) => set({ startMonth })}
                  />
                )}
              </div>
            </>
          )}
          {usesBand && (
            <>
              <div className="fields">
                <NumberField
                  label="절대 폭 (%p)"
                  value={form.bandAbs}
                  min={0.1}
                  max={100}
                  step={0.1}
                  onChange={(bandAbs) => set({ bandAbs })}
                />
                <NumberField
                  label="상대 폭 (%)"
                  value={form.bandRel}
                  min={0.1}
                  max={100}
                  step={0.1}
                  onChange={(bandRel) => set({ bandRel })}
                />
              </div>
              <p className="note">
                자산마다 둘 중 좁은 쪽을 써요. 5%p와 25%라면 목표 60%는 55~65%,
                목표 10%는 7.5~12.5%예요.
              </p>
            </>
          )}
          <p className="note">
            밴드는 매주 마지막 영업일에, 둘 다는 주기 날짜에만 확인해요.
          </p>
        </Card>
        <Card title="금액">
          <NumberField
            label="초기 투자금 (원)"
            value={form.capital}
            min={1}
            onChange={(capital) => set({ capital })}
          />
          <div className="fields">
            <NumberField
              label="매월 적립금 (원)"
              value={form.monthly}
              min={0}
              onChange={(monthly) => set({ monthly })}
            />
            {form.monthly > 0 && (
              <NumberField
                label="적립 일자"
                value={form.monthlyDay}
                min={1}
                max={31}
                onChange={(monthlyDay) => set({ monthlyDay })}
              />
            )}
          </div>
          <p className="note">
            없는 날은 그 달 말일, 휴장일은 다음 영업일로 미뤄요.
          </p>
          <p className="note">
            적립금 매수와 분배금 재투자는 리밸런싱 조건과 관계없이 항상 해요.
          </p>
        </Card>
      </fieldset>
      <ErrorText>{error}</ErrorText>
      {draft.status !== "확정" && (
        <div className="actions">
          <p className="note">
            저장하면 요약 화면에서 바뀐 전략을 볼 수 있어요.
          </p>
          <button type="submit" disabled={busy}>
            저장
          </button>
        </div>
      )}
    </form>
  );
}

function NumberField({
  label,
  value,
  onChange,
  ...limits
}: {
  label: string;
  value: number;
  min: number;
  max?: number;
  step?: number;
  onChange: (value: number) => void;
}) {
  // 지우는 동안에는 빈칸이 보이게 글자로 들고 있습니다
  const [text, setText] = useState(String(value));
  return (
    <label>
      {label}
      <input
        type="number"
        required
        {...limits}
        value={text}
        onChange={(e) => {
          setText(e.target.value);
          onChange(Number(e.target.value));
        }}
      />
    </label>
  );
}
