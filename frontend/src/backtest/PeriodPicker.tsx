import { day } from "../shared/format";
import type { Period } from "../shared/types";
import { ErrorText, Segments } from "../shared/ui";
import {
  isUnderAYear,
  lengthOf,
  presets,
  problemOf,
  type Range,
  samePeriod,
} from "./period";

/** 백테스트 기간을 버튼이나 날짜로 고릅니다. */
export function PeriodPicker({
  range,
  value,
  onChange,
}: {
  range: Range;
  value: Period;
  onChange: (period: Period) => void;
}) {
  const options = presets(range);
  const chosen = options.find((o) => samePeriod(o.period, value));
  const problem = problemOf(value, range);
  return (
    <div className="period">
      {options.length > 0 && (
        <Segments
          label="백테스트 기간"
          options={options.map((o) => ({ value: o.label, label: o.label }))}
          value={chosen?.label ?? ""}
          onChange={(label) =>
            onChange(options.find((o) => o.label === label)!.period)
          }
        />
      )}
      <div className="fields">
        <label>
          시작일
          <input
            type="date"
            value={value.start}
            min={range.from}
            max={range.to}
            onChange={(e) => onChange({ ...value, start: e.target.value })}
          />
        </label>
        <label>
          종료일
          <input
            type="date"
            value={value.end}
            min={range.from}
            max={range.to}
            onChange={(e) => onChange({ ...value, end: e.target.value })}
          />
        </label>
      </div>
      {problem ? (
        <ErrorText>{problem}</ErrorText>
      ) : (
        <p className="note">
          {day(value.start)} ~ {day(value.end)} · {lengthOf(value)}
          {isUnderAYear(value) &&
            " · 1년보다 짧으면 연평균 수익률과 변동성은 계산하지 않아요"}
        </p>
      )}
    </div>
  );
}
