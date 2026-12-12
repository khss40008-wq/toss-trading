export default async function verifyWorkbench(page, password, origin = "http://127.0.0.1:5173", prepareRecovery = false) {
  const nav = (name) => page.getByRole("navigation", { name: "관리 메뉴" }).getByRole("link", { name, exact: true });
  const panel = (name) => page.locator("section").filter({ has: page.getByRole("heading", { name, exact: true }) });
  const choose = async (parent, label, index = 1) => {
    const control = parent.getByRole("combobox", { name: label, exact: true });
    await control.locator("option").nth(index).waitFor({ state: "attached" });
    return (await control.selectOption({ index }))[0];
  };
  await page.setViewportSize({ width: 1440, height: 980 });
  await page.goto(origin);
  await page.getByLabel("사용자 이름").fill("browser-qa");
  await page.getByLabel("비밀번호").fill(password);
  await page.getByRole("button", { name: "로그인", exact: true }).click();
  await page.getByRole("heading", { name: "시장 대시보드" }).waitFor();
  await page.getByLabel("거래일 수").fill("12");
  await page.getByRole("button", { name: "데이터 생성" }).click();
  await page.getByRole("img", { name: "합성 일봉 가격 차트" }).waitFor();

  await nav("전략").click();
  const register = panel("이동평균 교차 전략");
  await register.getByLabel("전략 이름").fill("브라우저 이동평균");
  await register.getByLabel("식별자").fill("browser-sma");
  await register.getByRole("button", { name: "전략 등록" }).click();
  await register.getByRole("status").waitFor();
  await page.getByLabel("단기 평균 (거래일)").fill("1");
  await page.getByLabel("장기 평균 (거래일)").fill("2");
  await page.getByRole("button", { name: "버전 저장" }).click();
  await panel("전략 버전").getByRole("cell", { name: "2일" }).waitFor();

  await nav("백테스트").click();
  const backtestForm = panel("백테스트 실행");
  await choose(backtestForm, "전략");
  await choose(backtestForm, "전략 버전");
  await choose(backtestForm, "데이터셋");
  await choose(backtestForm, "종목");
  const queue = backtestForm.getByRole("button", { name: "백테스트 요청" });
  await queue.click();
  await page.getByRole("img", { name: "백테스트 자산곡선" }).waitFor({ timeout: 20000 });
  await queue.click();
  const compare = panel("백테스트 비교");
  await choose(compare, "기준 실행");
  await choose(compare, "비교 실행", 2);
  await compare.getByRole("button", { name: "비교하기" }).click();
  await compare.getByText("수익률 차이 (비율) · 0", { exact: true }).waitFor();

  await nav("모의매매").click();
  const account = panel("가상 계좌");
  await choose(account, "계좌 전략");
  await account.getByRole("button", { name: "가상 계좌 생성" }).click();
  await account.getByText("가상 현금", { exact: true }).waitFor();
  const risk = panel("위험 정책");
  await choose(risk, "허용 합성 종목");
  await risk.getByLabel("최대 주문액 (원)").fill("5000000");
  await risk.getByLabel("최대 포지션 (원)").fill("5000000");
  await risk.getByRole("button", { name: "정책 저장" }).click();
  await risk.getByRole("status").waitFor();
  const paper = panel("모의매매 시작");
  for (const label of ["전략", "전략 버전", "데이터셋", "종목", "위험 정책 버전"]) await choose(paper, label);
  await paper.getByRole("button", { name: "Paper 시작" }).click();
  await paper.getByText("모의매매 실행을 시작했습니다.", { exact: true }).waitFor();
  await panel("가상 실행과 주문").getByRole("cell", { name: "BUY", exact: true }).first().waitFor({ timeout: 20000 });
  if (prepareRecovery) return "Compose 브라우저 흐름과 가상 주문 확인. 복구 훈련용 실행 준비 완료";

  await nav("운영").click();
  const stop = panel("전체 비상 정지");
  await stop.getByRole("checkbox").check();
  await stop.getByRole("button", { name: "전체 비상 정지" }).click();
  await stop.getByText("전체 비상 정지를 확정했습니다. 변경 계좌 1개.", { exact: true }).waitFor();
  await page.setViewportSize({ width: 390, height: 844 });
  await nav("모의매매").click();
  await panel("가상 실행과 주문").getByRole("cell", { name: "STOPPED", exact: true }).waitFor();
  await page.getByRole("link", { name: "본문 바로가기" }).focus();
  await page.keyboard.press("Enter");
  if (await page.locator(":focus").getAttribute("id") !== "main-content") throw new Error("Skip link did not focus the main region");
  await page.getByRole("button", { name: "로그아웃" }).click();
  await page.getByRole("heading", { name: "관리자 로그인" }).waitFor();
  return "로그인 → 합성 데이터 → 전략 → 백테스트 2건·비교 → 가상 주문 → 비상 정지 → 모바일 키보드 탐색 → 로그아웃 통과";
}
