import {
  esc,
  icon,
  plot,
  when,
  sourceName,
  active,
  status,
  popup,
  external,
} from "./ui.js";

const jobRow = (j) => `<a href="#/job/${j.id}" class="record">
<span class="record-icon ${j.source}">${icon({ pdf: "file-text", quartet: "chart-scatter", dsh: "workflow", import: "file-json" }[j.source])}</span>
<span class="record-label"><strong>${esc(j.title)}</strong><small>${sourceName[j.source]} · ${esc(j.stage)}</small></span>
${status(j)}<time>${when(j.updated)}</time>${icon("chevron-right")}</a>`;
export function home(data) {
  const running = data.jobs.find(active);
  const cases = data.benchmark?.cases || [];
  return `<div class="page-title spread"><h1>复现工作台</h1>
 <button class="secondary" data-click="import">${icon("file-input")}导入记录</button></div>
 ${running ? `<div class="continuation">${jobRow(running)}</div>` : ""}
 <div class="workspace">
 <div class="upload">
 <div class="drop" id="drop">
 <span class="sheet"><i></i><b>PDF</b><em>${icon("arrow-up")}</em></span>
 <h2>拖入论文 PDF</h2><p>单个文件，最大 32 MB</p>
 <button class="primary" data-click="pdf">${icon("folder-open")}选择文件</button>
 </div>
 <div class="spread file-options">
 <span>${icon("hard-drive")} 本地读取</span>
 <label class="dsh"><input type="checkbox" id="dsh" ${data.capacity.dsh ? "" : "disabled"}>DSH 模型分析</label>
 <button class="plain" data-click="environment" title="查看运行条件" aria-label="查看运行条件">${icon("info")}</button>
 </div></div>
 <section class="reference">
 <div class="spread"><span class="eyeline">${icon("flask-conical")}本地实验</span><small>CPU · 无需联网</small></div>
 <div class="quartet">${Object.entries(data.series)
   .map(([k, v]) => `<div><b>${k}</b>${plot(v)}</div>`)
   .join("")}</div>
 <h2>安斯库姆四重奏</h2><p>4 组观测值 · 一元线性回归 · Anscombe, 1973</p>
 <button class="link" data-click="quartet">选择实验 ${icon("arrow-right")}</button></section>
 </div>
 ${
   data.jobs.length
     ? `<section class="list"><div class="spread"><h2>最近任务</h2><a class="muted" href="#/history">全部记录 ${icon("arrow-right")}</a></div>
 ${data.jobs.slice(0, 4).map(jobRow).join("")}</section>`
     : ""
 }
 ${
   cases.length
     ? `<section class="list"><div class="spread"><h2>评测论文</h2><a class="muted" href="#/evaluation">查看评测 ${icon("arrow-right")}</a></div>
 <div class="samples">${cases
   .map(
     (
       c,
     ) => `<button title="${esc(c.title)}" class="sample" data-click="sample" data-id="${esc(c.id)}">
 <img width="54" height="70" src="/api/papers/${esc(c.id)}" alt="">
 <span><strong>${esc(c.title)}</strong><small>${esc(c.pages)} 页 · PDF</small></span>${icon("arrow-up-right")}</button>`,
   )
   .join("")}</div></section>`
     : ""
 }
 `;
}
export function historyPage(data) {
  return `<div class="page-title spread"><h1>任务记录</h1><a href="#/" class="primary">${icon("plus")}新建任务</a></div>
 <div class="row filters"><label class="search">${icon("search")}<input type="search" placeholder="搜索论文或实验" id="query" aria-label="搜索论文或实验"></label>
 <select id="filter" aria-label="筛选状态"><option value="">全部状态</option><option value="waiting">等待确认</option><option value="running">进行中</option><option value="finished">已结束</option><option value="problem">失败或中断</option><option value="stopped">已停止</option></select></div>
 <div id="records">${filtered(data.jobs)}</div>`;
}
export function filtered(rows, q = "", filter = "") {
  const list = rows.filter(
    (j) =>
      j.title.toLowerCase().includes(q.toLowerCase()) &&
      (!filter ||
        (filter === "problem"
          ? ["error", "interrupted"].includes(j.status)
          : j.status === filter)),
  );
  return (
    list.map(jobRow).join("") ||
    `<p class="empty">${rows.length ? "没有匹配的记录" : "暂无任务记录"}</p>`
  );
}
export function environment(capacity) {
  popup(
    "本地环境",
    `<p class="sub">当前项目检测到的运行条件</p><dl class="facts">
 ${[
   ["本地 PDF 与回归计算", true],
   ["Git 仓库获取", capacity.git],
   [`DSH · ${esc(capacity.model)}`, capacity.dsh],
   ["Docker 客户端", capacity.docker],
   ["团队实验执行器", capacity.runner],
   ["团队指标与判定", capacity.metrics],
 ]
   .map(
     ([label, ok]) =>
       `<dt>${label}</dt><dd class="${ok ? "green" : ""}">${ok ? "已检测到" : "未检测到"}</dd>`,
   )
   .join("")}
 </dl><p class="note">检测范围限本机配置与程序文件。没有验证模型余额、授权或 Docker 引擎状态。</p>
 <p class="sub">任务保存在项目的 <code>artifacts/studio</code> 目录。</p>`,
  );
}
const stages = {
  correct: "正确",
  incorrect: "未命中",
  uncovered: "未覆盖",
  uncertain: "待核对",
};
export function evaluation(data) {
  const b = data.benchmark;
  if (!b)
    return `<div class="page-title"><h1>评测集</h1></div><p>本机尚无评测记录。</p><code>python -m app.studio.evaluation</code>`;
  return `<div class="page-title spread"><h1>评测集</h1><a href="/api/evaluation" download="summary.json" class="secondary">${icon("download")}导出记录</a></div>
 <div class="spread baseline"><h2>${b.mode === "offline" ? "本地论文评测" : "外部结果复核"}</h2><span class="muted">${b.cases.length} 篇论文 · 每篇 ${b.repeats} 轮 · ${when(b.generated_at)}</span></div>
 <div class="table-scroll"><table><thead><tr><th>论文与指定实验</th>${b.stages.map((s) => `<th>${esc(s.label)}</th>`).join("")}</tr></thead>
 <tbody>${b.cases
   .map(
     (
       c,
     ) => `<tr><th><a href="#/evaluation/${esc(c.id)}">${esc(c.title)} ${icon("chevron-right")}</a><small>${esc(c.experiment)}</small></th>
 ${b.stages
   .map((s) => {
     const stage = c.stages[s.id];
     return `<td data-label="${esc(s.label)}"><a class="check ${esc(stage.status)}" title="${esc(stage.reason)}" href="#/evaluation/${esc(c.id)}">${stages[stage.status]}</a></td>`;
   })
   .join("")}</tr>`,
   )
   .join("")}</tbody>
 <tfoot>${[
   ["正确 / 可判断", "correct", "judged"],
   ["结果一致 / 已重复", "stable", "repeated"],
 ]
   .map(
     ([label, num, den]) =>
       `<tr><th>${label}</th>${b.stages.map((s) => `<td data-label="${esc(s.label)}">${s[den] ? s[num] + " / " + s[den] : "未评测"}</td>`).join("")}</tr>`,
   )
   .join("")}</tfoot></table></div>
 <p class="note">${b.mode === "offline" ? "仓库发现只使用 PDF 中的链接。静态检查和报告生成不计作实验执行。" : ""}未覆盖和待核对的项目不计入准确率。</p>`;
}
export function casePage(data, id) {
  const c = data.benchmark?.cases.find((item) => item.id === id);
  if (!c) return evaluation(data);
  return `<a class="crumb" href="#/evaluation">${icon("arrow-left")}评测集</a><div class="page-title spread"><h1>${esc(c.title)}</h1><button class="primary" data-click="sample" data-id="${esc(c.id)}">${icon("file-text")}分析论文</button></div>
 <div class="row">${external(c.paper_url, "论文原文")}${external(c.repo_url + "/tree/" + c.commit, "参考仓库 · " + c.commit.slice(0, 8))}</div><h2 class="section-title">${esc(c.experiment)}</h2>
 <dl class="facts"><dt>数据集</dt><dd>${esc(c.dataset)}</dd><dt>论文目标</dt><dd><strong>${esc(c.metric)} · ${esc(c.target)}</strong></dd><dt>原文依据</dt><dd>${esc(c.target_source)}</dd></dl>
 ${data.benchmark.stages
   .map((s) => {
     const a = c.stages[s.id];
     return `<div class="case-row"><b>${esc(s.label)}</b><span class="check ${esc(a.status)}">${stages[a.status]}</span><span>${esc(a.reason)}</span></div>`;
   })
   .join("")}
 <dl class="facts"><dt>首选仓库</dt><dd>${external(c.top_url, c.top_url || "未发现")}</dd><dt>参考仓库排名</dt><dd>${esc(c.rank ?? "未命中")}</dd>${c.inspection ? `<dt>仓库静态检查</dt><dd>${c.inspection.dependencies} 个依赖 · ${c.inspection.entries} 个入口 · ${c.inspection.commands} 条候选命令</dd>` : ""}</dl>
<h2 class="section-title">每轮记录</h2><div class="row">${c.rounds.map((r) => `<a class="secondary" href="/api/evidence/${esc(r.evidence)}" download="${esc(c.id)}-${r.attempt}.json">${icon("download")}第 ${r.attempt} 轮 · JSON</a>`).join("")}</div>`;
}
