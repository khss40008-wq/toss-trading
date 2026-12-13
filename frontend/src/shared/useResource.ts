import { useEffect, useState } from "react";
import { request } from "./api";

export function useResource<T>(path: string | null, revision = 0, poll = 0) {
  const [result, setResult] = useState<{ path: string; revision: number; data?: T; error: string }>();
  useEffect(() => {
    if (!path) return;
    const activePath = path;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function load() {
      try {
        const data = await request<T>(activePath, { signal: controller.signal });
        if (!controller.signal.aborted) {
          setResult({ path: activePath, revision, data, error: "" });
        }
      } catch (problem) {
        if (!controller.signal.aborted) setResult((previous) => ({
          path: activePath, revision,
          data: previous?.path === activePath && previous.revision === revision ? previous.data : undefined,
          error: problem instanceof Error ? problem.message : "조회에 실패했습니다.",
        }));
      }
      if (poll && !controller.signal.aborted) timer = setTimeout(load, poll);
    }
    void load();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [path, revision, poll]);
  return result?.path === path && result.revision === revision
    ? { data: result.data, error: result.error } : { data: undefined, error: "" };
}
