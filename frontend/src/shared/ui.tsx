import type { ReactNode } from "react";

export function Card({
  title,
  children,
}: {
  title?: string;
  children: ReactNode;
}) {
  return (
    <section className="card">
      {title && <h2>{title}</h2>}
      {children}
    </section>
  );
}

export function Chip({
  strong = false,
  children,
}: {
  strong?: boolean;
  children: ReactNode;
}) {
  return <span className={strong ? "chip strong" : "chip"}>{children}</span>;
}

/** 여러 개 중 하나를 고르는 칸. */
export function Segments<T extends string>({
  label,
  options,
  value,
  onChange,
}: {
  label: string;
  options: { value: T; label: string }[];
  value: T;
  onChange: (value: T) => void;
}) {
  return (
    <div className="segments" role="group" aria-label={label}>
      {options.map((o) => (
        <button
          key={o.value}
          type="button"
          aria-pressed={o.value === value}
          onClick={() => onChange(o.value)}
        >
          {o.label}
        </button>
      ))}
    </div>
  );
}

const STEPS = ["문장으로 말하기", "전략 확인", "백테스트", "운용 시작"];

export function Stepper({ step }: { step: 1 | 2 | 3 | 4 }) {
  return (
    <ol className="stepper">
      {STEPS.map((label, i) => (
        <li
          key={label}
          data-done={i < step}
          aria-current={i + 1 === step ? "step" : undefined}
        >
          {i + 1} {label}
        </li>
      ))}
    </ol>
  );
}

export function ErrorText({ children }: { children: string | null }) {
  return (
    children && (
      <p className="error" role="alert">
        {children}
      </p>
    )
  );
}

/** 읽는 중이거나 읽지 못했을 때 화면 대신 보여 줍니다. */
export function Loading({ error }: { error: string | null }) {
  return error ? (
    <ErrorText>{error}</ErrorText>
  ) : (
    <p className="note" role="status">
      불러오는 중이에요.
    </p>
  );
}
