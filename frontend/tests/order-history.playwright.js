async (page) => {
  await page.unrouteAll();
  let balanceFails = true;
  let totalOrderFailure = false;
  const scopes = [];
  await page.route("**/api/v1/**", async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname.slice("/api/v1".length);
    const fixtures = {
      "/session": { username: "fixture" },
      "/session/csrf": { csrf_token: "fixture" },
      "/toss-terminal": { enabled: true },
      "/toss-terminal/stocks": [],
      "/toss-accounts/choices": { accounts: [{ key: "a", label: "계좌 A" }, { key: "b", label: "계좌 B" }], selected: null },
    };
    if (path === "/toss-accounts/overview") {
      return route.fulfill({ status: balanceFails ? 503 : 200, json: {
        selected: request.postDataJSON().key, overview: { buying_power_krw: "1000", market_value_krw: "0", items: [] },
      } });
    }
    if (path === "/toss-accounts/orders") {
      scopes.push(request.postDataJSON().key);
      if (request.headers()["x-csrf-token"] !== "fixture") throw new Error("Missing CSRF");
      return route.fulfill({ json: { orders: {
        open: totalOrderFailure ? [] : [{ key: "a-order", symbol: "005930", side: "BUY", currency: "KRW", status: "PENDING",
          order_type: "LIMIT", price: "1000", quantity: "1", filled_quantity: "0", average_filled_price: null,
          ordered_at: "2026-12-14T10:00:00+09:00", filled_at: null }],
        closed: [], open_error: totalOrderFailure ? "RATE_LIMITED" : null, closed_error: "RATE_LIMITED", closed_truncated: false,
        closed_from: "2026-12-08", closed_to: "2026-12-14",
      } } });
    }
    return route.fulfill({ status: path in fixtures ? 200 : 404, json: fixtures[path] ?? {} });
  });
  await page.goto("http://127.0.0.1:45264/");
  const select = page.getByLabel("조회 계좌");
  await select.selectOption("a");
  await page.getByText("실계좌를 조회하지 못했습니다.").waitFor();
  await page.getByRole("button", { name: "주문 조회", exact: true }).click();
  const order = page.locator("td").filter({ hasText: "005930" });
  await order.waitFor();
  await page.getByText(/주문 조회가 불완전합니다/).waitFor();
  totalOrderFailure = true;
  await page.getByRole("button", { name: "새로고침", exact: true }).click();
  await page.getByText(/이전 조회 결과를 표시합니다/).waitFor();
  await order.waitFor();
  balanceFails = false;
  await page.getByRole("button", { name: "계좌 새로고침" }).click();
  await page.locator(".live-account-balances dd:visible, .live-summary strong:visible")
    .filter({ hasText: "1,000원" }).waitFor();
  await order.waitFor();
  await select.selectOption("b");
  await order.waitFor({ state: "detached" });
  if (scopes.join(",") !== "a,a") throw new Error("Unexpected account order query");
  return "balance failure, same-account refresh, partial history and account isolation passed";
}
