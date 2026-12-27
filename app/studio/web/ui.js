export const $ = (selector) => document.querySelector(selector);
export const esc = (s) =>
  String(s ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
export const icon = (id) =>
  `<svg class="icon" aria-hidden="true"><use href="icons.svg#${id}"/></svg>`;
export const external = (url, label) =>
  /^https?:\/\//i.test(url)
    ? `<a class="link" href="${esc(url)}" target="_blank" rel="noreferrer">${esc(label)} ${icon("arrow-up-right")}</a>`
    : esc(label);
export const num = (value) =>
  value == null ? "未提供" : String(Number(Number(value).toPrecision(8)));
export const percent = (value) =>
  value == null ? "未提供" : num(value * 100) + "%";
export const when = (value, clock = false) =>
  new Date(value).toLocaleString(
    "zh-CN",
    clock
      ? { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false }
      : {
          month: "2-digit",
          day: "2-digit",
          hour: "2-digit",
          minute: "2-digit",
          hour12: false,
        },
  );
export const sourceName = {
  pdf: "PDF 分析",
  dsh: "论文复现",
  import: "外部记录",
};
export const active = (j) =>
  ["waiting", "running", "stopping"].includes(j.status);
export const states = {
  waiting: "等待确认",
  error: "处理失败",
  finished: "已结束",
  running: "进行中",
  stopped: "已停止",
  interrupted: "已中断",
  stopping: "正在停止",
};
export const status = (j) =>
  `<span class="status ${j.status}">${j.paused_reason && !active(j) ? "已暂停" : j.status === "finished" && j.checkpoint ? { analysis: "分析完成", paper: "已保存", environment: "计划已保存", build: "待准备环境", execution: "等待执行" }[j.checkpoint] || "待继续" : states[j.status]}</span>`;
export const tool = (action, id, label) =>
  `<button class="tool" type="button" title="${esc(label)}" aria-label="${esc(label)}" data-click="${action}">${icon(id)}</button>`;
export function popup(title, body) {
  const d = $("#dialog");
  d.innerHTML = `<div class="spread"><h2 id="dialog-title">${esc(title)}</h2>${tool("close", "x", "关闭")}</div>${body}`;
  if (!d.open) d.showModal();
}
let toast;
export function notify(message) {
  clearTimeout(toast);
  const box = $("#feedback");
  box.textContent = message;
  box.hidden = false;
  toast = setTimeout(() => (box.hidden = true), 6000);
}
export async function api(path, body, extraHeaders = {}) {
  const opt =
    body === undefined
      ? {}
      : {
          method: "POST",
          headers: { "X-Paper2Run": "studio", ...extraHeaders },
          body: body instanceof File ? body : JSON.stringify(body),
        };
  const response = await fetch("/api/" + path, opt);
  const data = await response.json();
  if (!response.ok) throw Error(data.error || "操作失败，请重试。");
  return data;
}
