import React from "react";
import { createRoot } from "react-dom/client";

const root = document.getElementById("root");
if (!root) throw new Error("root element is missing");

createRoot(root).render(
  <React.StrictMode>
    <main><h1>합성 투자 연구</h1><p>개발 환경 준비 중</p></main>
  </React.StrictMode>,
);
