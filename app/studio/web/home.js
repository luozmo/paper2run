import { esc, icon, when, sourceName, active, status } from "./ui.js";
import { live, batchState } from "./series.js";

const rowState = (j) => (j.series ? batchState(j.series) : j.status);
const currentJob = (j) => active(j) || live(j.series);

const next = (j) =>
  j.status === "waiting"
    ? "继续"
    : j.status === "running"
      ? "查看进度"
      : j.checkpoint
        ? "打开任务"
        : "查看结果";
function jobRow(j) {
  if (j.series) {
    const r = j.series;
    const state = rowState(j);
    const label =
      r.status === "completed"
        ? "已核验"
        : r.status === "paused"
          ? "已暂停"
          : live(r)
            ? "进行中"
            : "已中断";
    return `<a href="#/series/${j.id}/${r.id}" class="record">
    <span class="record-icon pdf">${icon("file-text")}</span>
    <span class="record-label"><strong>${esc(j.title)}</strong><small>${r.origin === "import" ? "历史实测" : "正式实验"} · 一维正弦回归 · 已完成 ${r.completed} / 5 组</small></span>
    <span class="status ${state}">${label}</span><time>${when(j.updated)}</time><span class="next">${state === "finished" ? "查看结果" : live(r) ? "查看进度" : "查看并继续"} ${icon("chevron-right")}</span></a>`;
  }
  return `<a href="#/job/${j.id}" class="record">
 <span class="record-icon ${j.source}">${icon(j.source === "import" ? "file-json" : "file-text")}</span>
 <span class="record-label"><strong>${esc(j.title)}</strong><small>${esc([j.sample ? "示例论文" : sourceName[j.source], j.experiment, j.stage].filter(Boolean).join(" · "))}</small></span>
 ${status(j)}<time>${when(j.updated)}</time><span class="next">${next(j)} ${icon("chevron-right")}</span></a>`;
}
function sample(c) {
  const thumb = c.available
    ? `<img width="64" height="82" src="/api/papers/${esc(c.id)}" alt="">`
    : `<span class="paper-type">${icon("file-text")}</span>`;
  return `<button class="sample" data-click="sample" data-id="${esc(c.id)}">${thumb}
 <span><strong>${esc(c.title)}</strong><small>${esc(c.experiment)}</small>
 <small>${c.available ? "本地 PDF" : "从 arXiv 获取 PDF"}</small></span>
 <span class="link">${icon("arrow-right")}</span></button>`;
}
export function home(data) {
  const current = data.jobs.find(currentJob);
  const recent = data.jobs.filter((j) => !currentJob(j)).slice(0, 4);
  return `<div class="page-title"><h1>开始复现论文</h1></div>
 ${current ? `<div class="continuation">${jobRow(current)}</div>` : ""}
 <div class="drop paper-drop" id="drop">
  <span class="sheet"><i></i><b>PDF</b><em>${icon("arrow-up")}</em></span>
  <h2>将论文 PDF 拖到这里</h2>
  <p>本地读取 · 单个文件不超过 32 MB</p>
  <button class="primary" data-click="pdf">${icon("folder-open")}上传论文</button>
 </div>
 <section class="list"><h2>使用示例论文</h2><div class="papers">${data.samples.map(sample).join("")}</div></section>
 ${
   recent.length
     ? `<section class="list"><div class="spread"><h2>最近任务</h2><a class="muted" href="#/history">全部记录 ${icon("arrow-right")}</a></div>
 ${recent.map(jobRow).join("")}</section>`
     : ""
 }`;
}
export function historyPage(data) {
  return `<div class="page-title spread"><h1>任务记录</h1><div class="row history-tools"><button class="secondary" data-click="restore">${icon("folder-open")}接续旧任务</button><button class="secondary" data-click="import">${icon("file-input")}导入记录</button><a href="#/" class="primary">${icon("plus")}新建任务</a></div></div>
 <div class="row filters"><label class="search">${icon("search")}<input type="search" placeholder="搜索论文或实验" id="query" aria-label="搜索论文或实验"></label>
 <select id="filter" aria-label="筛选状态"><option value="">全部状态</option><option value="waiting">等待确认</option><option value="paused">已暂停</option><option value="running">进行中</option><option value="finished">已保存或结束</option><option value="problem">失败或中断</option><option value="stopped">已停止</option></select></div>
 <div id="records">${filtered(data.jobs)}</div>`;
}
export function filtered(rows, q = "", filter = "") {
  const list = rows.filter(
    (j) =>
      [j.title, j.experiment]
        .join(" ")
        .toLowerCase()
        .includes(q.toLowerCase()) &&
      (!filter ||
        (filter === "problem"
          ? ["error", "interrupted"].includes(rowState(j))
          : rowState(j) === filter)),
  );
  return (
    list.map(jobRow).join("") ||
    `<p class="empty">${rows.length ? "没有匹配的记录" : "暂无任务记录"}</p>`
  );
}
