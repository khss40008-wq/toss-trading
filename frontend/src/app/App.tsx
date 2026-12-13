import { useEffect, useState } from "react";
import { Backtests, Dashboard, Strategies } from "../features/research";
import { Operations, Paper } from "../features/paper";
import { TossPaper } from "../features/tossPaper";
import { TossAccounts } from "../features/tossAccounts";
import { TossManual } from "../features/tossManual";
import { ApiError, command, login, request } from "../shared/api";
import type { Dataset, Instrument, Page, Session, Strategy } from "../shared/api";
import { Field, Form, picked } from "../shared/ui";
import { useResource } from "../shared/useResource";

const pages = [
  { id: "dashboard", label: "대시보드", title: "시장 대시보드", view: Dashboard },
  { id: "strategies", label: "전략", title: "전략 연구소", view: Strategies },
  { id: "backtests", label: "백테스트", title: "백테스트와 비교", view: Backtests },
  { id: "paper", label: "모의매매", title: "Paper 운용", view: Paper },
  { id: "toss-paper", label: "실제 시세", title: "토스증권 시세", view: TossPaper },
  { id: "toss-accounts", label: "실계좌 조회", title: "실계좌 보유 종목", view: TossAccounts },
  { id: "toss-manual", label: "실주문", title: "수동 실주문", view: TossManual },
  { id: "operations", label: "운영", title: "운영과 안전", view: Operations },
] as const;

function currentPage() {
  return pages.find((page) => page.id === location.hash.slice(1)) ?? pages[0];
}

function Brand() {
  return <div className="brand"><span className="brand-mark" aria-hidden="true"><i /><i /><i /></span>
    <div><strong>시장 연구소</strong><small>합성 투자 워크벤치</small></div></div>;
}

function Workbench({ session, logout }: { session: Session & { csrf_token: string }; logout: () => Promise<void> }) {
  const [page, setPage] = useState(currentPage);
  const [revision, setRevision] = useState(0);
  const [error, setError] = useState("");
  const [leaving, setLeaving] = useState(false);
  const instruments = useResource<Page<Instrument>>("/market/instruments?limit=200", revision);
  const strategies = useResource<Page<Strategy>>("/strategies?limit=200", revision);
  const datasets = useResource<Page<Dataset>>("/datasets?limit=200", revision);
  useEffect(() => {
    const update = () => setPage(currentPage());
    window.addEventListener("hashchange", update);
    return () => window.removeEventListener("hashchange", update);
  }, []);
  const View = page.view;
  const mode = page.id === "toss-manual" ? "Live · 수동 주문" : page.id === "toss-accounts" ? "토스증권 · 읽기 전용" : page.id === "toss-paper" ? "실제 시세 · Paper 미리보기" : "합성 데이터 · Paper";
  const subtitle = page.id === "toss-manual" ? "국내 지정가 매수·매도" : page.id === "toss-accounts" ? "보유 종목과 매수 가능 금액" : page.id === "toss-paper" ? "국내 주식 현재가" : "국내 일봉 시뮬레이션 · 원화 · KST";
  return <>
    <a className="skip" href="#main-content" onClick={(event) => {
      event.preventDefault();
      document.getElementById("main-content")?.focus();
    }}>본문 바로가기</a>
    <aside className="sidebar">
      <Brand />
      <nav aria-label="관리 메뉴">{pages.map((entry) => <a href={`#${entry.id}`} key={entry.id}
        aria-current={page.id === entry.id ? "page" : undefined}><span className="nav-dot" />{entry.label}</a>)}</nav>
      <div className="sidebar-foot"><span className="mode-dot" />{mode}</div>
    </aside>
    <div className="workspace">
      <div className="topbar"><span className="mode">{mode}</span>
        <div className="actions"><span className="username">{session.username}</span>
          <button type="button" className="secondary" disabled={leaving} onClick={async () => {
            setLeaving(true);
            try { await logout(); } catch (problem) {
              setError(problem instanceof Error ? problem.message : "로그아웃을 확인하지 못했습니다.");
            } finally { setLeaving(false); }
          }}>로그아웃</button></div>
      </div>
      <main id="main-content" tabIndex={-1}>
        <header className="page-title"><h1>{page.title}</h1>
          <p>{subtitle}</p></header>
        {(error || instruments.error || strategies.error || datasets.error) &&
          <p className="error" role="alert">{error || instruments.error || strategies.error || datasets.error}</p>}
        <View key={page.id} token={session.csrf_token} strategies={strategies.data?.items ?? []}
          datasets={datasets.data?.items ?? []} instruments={instruments.data?.items ?? []}
          revision={revision} refresh={() => setRevision((value) => value + 1)} />
      </main>
    </div>
  </>;
}

export default function App() {
  const [session, setSession] = useState<(Session & { csrf_token: string }) | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  useEffect(() => {
    const abort = new AbortController();
    async function restore() {
      try {
        const current = await request<Session>("/session", { signal: abort.signal });
        const { csrf_token } = await request<{ csrf_token: string }>("/session/csrf", { signal: abort.signal });
        if (!abort.signal.aborted) setSession({ ...current, csrf_token });
      } catch (problem) {
        if (!abort.signal.aborted && !(problem instanceof ApiError && problem.status === 401)) {
          setError("관리자 연결 상태를 확인하지 못했습니다.");
        }
      } finally {
        if (!abort.signal.aborted) setLoading(false);
      }
    }
    void restore();
    return () => abort.abort();
  }, []);

  if (session) return <Workbench session={session} logout={async () => {
    await command("/session", session.csrf_token, undefined, "DELETE");
    setSession(null);
    location.hash = "dashboard";
  }} />;
  return <main className="login-screen">
    <div className="login-content"><Brand />
      <section className="login-card"><span className="mode">합성 데이터 전용</span>
        <h1>관리자 로그인</h1>
        <p>전략 연구와 가상 계좌를 관리합니다.</p>
        {error && <p role="alert" className="error">{error}</p>}
        {loading ? <p role="status">세션을 확인하는 중입니다.</p> :
          <Form label="로그인" submit={async (data) => {
            const current = await login(picked(data, "username"), String(data.get("password") ?? ""));
            if (!current.csrf_token) throw new Error("로그인 세션을 확인하지 못했습니다.");
            setError("");
            setSession({ ...current, csrf_token: current.csrf_token });
          }}>
            <Field label="사용자 이름"><input name="username" required autoComplete="username" /></Field>
            <Field label="비밀번호"><input name="password" required type="password" autoComplete="current-password" /></Field>
          </Form>}
      </section>
    </div>
  </main>;
}
