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
  quartet: "本地实算",
  pdf: "PDF 分析",
  dsh: "DSH 工作流",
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
  `<span class="status ${j.status}">${states[j.status]}</span>`;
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
export async function api(path, body) {
  const opt =
    body === undefined
      ? {}
      : {
          method: "POST",
          headers: { "X-Paper2Run": "studio" },
          body: body instanceof File ? body : JSON.stringify(body),
        };
  const response = await fetch("/api/" + path, opt);
  const data = await response.json();
  if (!response.ok) throw Error(data.error || "操作失败，请重试。");
  return data;
}
export function plot(points, fit = null, axes = false) {
  if (!points) return "";
  const w = axes ? 342 : 158,
    h = axes ? 190 : 91,
    pad = axes ? 25 : 8;
  const x = (v) => pad + (v / 20) * (w - pad * 1.5),
    y = (v) => h - pad - ((h - pad * 1.5) * v) / 15;
  const ticks = (a, fn) => a.map(fn).join("");
  const trend = fit
    ? `<line x1="${x(0)}" y1="${y(fit["截距"])}" x2="${x(20)}" y2="${y(fit["截距"] + 20 * fit["回归斜率"])}" class="fit"/>`
    : "";
  return `<svg class="plot" viewBox="0 0 ${w} ${h}" role="img" aria-label="${points.length} 组观测值的散点图${fit ? "和回归直线" : ""}">
 ${ticks([0, 5, 10, 15], (i) => `<path d="M${x(0)},${y(i)}H${x(20)}"/>${axes ? `<text x="${x(0) - 7}" y="${y(i) + 4}" text-anchor="end">${i}</text>` : ""}`)}
 ${ticks([0, 5, 10, 15, 20], (i) => `<path d="M${x(i)},${y(0)}V${y(15)}"/>${axes ? `<text x="${x(i)}" y="${h - 5}" text-anchor="middle">${i}</text>` : ""}`)}
 ${trend}${ticks(points, ([a, b]) => `<circle cx="${x(a)}" cy="${y(b)}" r="${axes ? 4 : 2.7}"><title>x = ${esc(a)}, y = ${esc(b)}</title></circle>`)}</svg>`;
}
