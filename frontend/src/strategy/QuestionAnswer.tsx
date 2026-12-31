import { api } from "../shared/api";
import { useLoad } from "../shared/hooks";
import type { Reply } from "../shared/types";
import { Card, ErrorText } from "../shared/ui";

// 화면을 옮겨 다녀도 같은 질문을 다시 묻지 않습니다
const asked = new Map<string, Promise<Reply>>();

function ask(text: string) {
  const known = asked.get(text);
  if (known) return known;
  const reply = api.ask(text);
  asked.set(text, reply);
  reply.catch(() => asked.delete(text));
  return reply;
}

/** 문장에 섞인 질문의 답. 전략을 먼저 보여 주고 답은 따로 받습니다. */
export function QuestionAnswer({ text }: { text: string }) {
  const { data, error } = useLoad(() => ask(text));
  return (
    <Card title="물어보신 것">
      {data ? (
        <AnswerText reply={data} />
      ) : error ? (
        <ErrorText>{error}</ErrorText>
      ) : (
        <p className="note" role="status">
          사전에서 찾아 답을 쓰고 있어요.
        </p>
      )}
    </Card>
  );
}

export function AnswerText({ reply }: { reply: Reply }) {
  return (
    <>
      <p className="lines">{reply.text}</p>
      {reply.sources.length > 0 && (
        <p className="note">찾아본 항목: {reply.sources.join(", ")}</p>
      )}
    </>
  );
}
