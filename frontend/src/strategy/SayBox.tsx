import { useEffect, useState } from "react";

/** 문장 입력칸. 보내지 못하면 쓴 문장을 그대로 둡니다. */
export function SayBox({
  label,
  placeholder,
  busy,
  examples = [],
  onSend,
}: {
  label: string;
  placeholder: string;
  busy: boolean;
  examples?: string[];
  onSend: (text: string) => void;
}) {
  const [text, setText] = useState("");
  return (
    <>
      <form
        className="say"
        onSubmit={(e) => {
          e.preventDefault();
          if (text.trim()) onSend(text.trim());
        }}
      >
        <input
          aria-label={label}
          placeholder={placeholder}
          value={text}
          maxLength={1000}
          onChange={(e) => setText(e.target.value)}
        />
        <button type="submit" disabled={busy || !text.trim()}>
          {busy ? "읽는 중" : "보내기"}
        </button>
      </form>
      {examples.length > 0 && (
        <div className="chips">
          {examples.map((example) => (
            <button
              key={example}
              type="button"
              className="chip"
              onClick={() => setText(example)}
            >
              {example}
            </button>
          ))}
        </div>
      )}
      {busy && <Reading />}
    </>
  );
}

function Reading() {
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    const timer = setInterval(() => setSeconds((s) => s + 1), 1000);
    return () => clearInterval(timer);
  }, []);
  return (
    <p className="note">
      <span role="status">문장을 읽고 있어요.</span>
      {seconds >= 2 &&
        ` 복잡한 문장은 AI가 읽느라 1분쯤 걸릴 수 있어요. ${seconds}초 지났어요.`}
    </p>
  );
}
