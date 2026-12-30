import { useEffect, useState } from "react";

/** 주소의 # 뒤를 "/"로 나눈 값. "#drafts/dr_1/flow" → ["drafts", "dr_1", "flow"] */
export function parseRoute(hash: string): string[] {
  const parts = hash.replace(/^#/, "").split("/").filter(Boolean);
  return parts.length > 0 ? parts.map(decodeURIComponent) : ["new"];
}

export function useRoute(): string[] {
  const [hash, setHash] = useState(() => window.location.hash);
  useEffect(() => {
    const onChange = () => {
      setHash(window.location.hash);
      window.scrollTo(0, 0);
    };
    window.addEventListener("hashchange", onChange);
    return () => window.removeEventListener("hashchange", onChange);
  }, []);
  return parseRoute(hash);
}

export function goTo(...parts: (string | number)[]) {
  window.location.hash = parts.map((p) => encodeURIComponent(p)).join("/");
}
