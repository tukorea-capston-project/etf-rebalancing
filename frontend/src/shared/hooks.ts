import { useCallback, useEffect, useRef, useState } from "react";
import { messageOf } from "./api";

/** 화면에 처음 들어왔을 때 데이터를 읽습니다. 다른 데이터를 볼 때는 컴포넌트에 key를 줍니다. */
export function useLoad<T>(load: () => Promise<T>) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const first = useRef(load);
  useEffect(() => {
    let alive = true;
    first.current().then(
      (value) => alive && setData(value),
      (e: unknown) => alive && setError(messageOf(e)),
    );
    return () => {
      alive = false;
    };
  }, []);
  return { data, error, setData };
}

/** 버튼으로 보내는 요청. 끝날 때까지 busy라서 두 번 보내지 않습니다. */
export function useAction() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const run = useCallback(async (action: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (e) {
      setError(messageOf(e));
    } finally {
      setBusy(false);
    }
  }, []);
  return { busy, error, run };
}
