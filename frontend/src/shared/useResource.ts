import { useEffect, useState } from "react";
import { request } from "./api";

export function useResource<T>(path: string | null, revision = 0, poll = 0) {
  const [data, setData] = useState<T>();
  const [error, setError] = useState("");
  useEffect(() => {
    if (!path) {
      setData(undefined);
      setError("");
      return;
    }
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    setData(undefined);
    async function load() {
      try {
        const result = await request<T>(path!, { signal: controller.signal });
        if (!controller.signal.aborted) {
          setData(result);
          setError("");
        }
      } catch (problem) {
        if (!controller.signal.aborted) setError(problem instanceof Error ? problem.message : "조회에 실패했습니다.");
      }
      if (poll && !controller.signal.aborted) timer = setTimeout(load, poll);
    }
    void load();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [path, revision, poll]);
  return { data, error };
}
