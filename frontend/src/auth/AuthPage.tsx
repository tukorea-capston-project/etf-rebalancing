import { type FormEvent, useState } from "react";
import { api } from "../shared/api";
import { useAction } from "../shared/hooks";
import type { User } from "../shared/types";
import { ErrorText } from "../shared/ui";

export function AuthPage({
  signUp,
  onSignedIn,
}: {
  signUp: boolean;
  onSignedIn: (user: User) => void;
}) {
  const { busy, error, run } = useAction();
  const [mismatch, setMismatch] = useState(false);

  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = new FormData(e.currentTarget);
    const email = String(form.get("email"));
    const password = String(form.get("password"));
    const different = signUp && password !== form.get("password2");
    setMismatch(different);
    if (different) return;
    void run(async () =>
      onSignedIn(await (signUp ? api.signUp : api.logIn)(email, password)),
    );
  }

  return (
    <main className="auth">
      <form className="card" onSubmit={submit}>
        <h1>{signUp ? "회원가입" : "ETF 리밸런싱"}</h1>
        {!signUp && <p className="note">문장으로 만드는 내 ETF 포트폴리오</p>}
        <label>
          이메일
          <input name="email" type="email" autoComplete="email" required />
        </label>
        <label>
          비밀번호
          <input
            name="password"
            type="password"
            autoComplete={signUp ? "new-password" : "current-password"}
            minLength={signUp ? 8 : undefined}
            required
          />
        </label>
        {signUp && (
          <>
            <label>
              비밀번호 확인
              <input
                name="password2"
                type="password"
                autoComplete="new-password"
                required
              />
            </label>
            <p className="note">
              8자 이상으로 정해 주세요. 실전 모드 전환과 실전 청산 때 다시
              입력받는 데도 써요.
            </p>
          </>
        )}
        <ErrorText>{mismatch ? "두 비밀번호가 서로 달라요." : error}</ErrorText>
        <button type="submit" disabled={busy}>
          {signUp ? "가입하기" : "로그인"}
        </button>
        <p className="note">
          {signUp ? "이미 계정이 있나요? " : "계정이 없나요? "}
          <a href={signUp ? "#login" : "#signup"}>
            {signUp ? "로그인" : "회원가입"}
          </a>
        </p>
      </form>
    </main>
  );
}
