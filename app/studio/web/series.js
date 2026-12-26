import { $, esc, icon, api, when, popup, external } from "./ui.js";

const names = {
  running: "训练中",
  pausing: "等待暂停",
  publishing: "核验中",
  paused: "已暂停",
  interrupted: "已中断",
  error: "未完成",
  completed: "已核验",
};
export const live = (r) =>
  ["running", "pausing", "publishing"].includes(r?.status);
export const batchState = (r) =>
  live(r)
    ? "running"
    : r.status === "completed"
      ? "finished"
      : r.status === "paused"
        ? "paused"
        : "interrupted";
const place = (r) =>
  r.origin === "import" ? "历史实测 · 命令行导入" : "工作台实测";
const stamp = (r) => `${when(r.created)} · ${place(r)} · ${names[r.status]}`;
const url = (id, r) => `#/series/${id}/${r.id}`;
const mins = (seconds) => Math.max(1, Math.round(seconds / 60));
function estimate(job, batch, groups) {
  const completed = job.series.find((r) => r.id === batch)?.results || [];
  const history = job.series.find((r) => r.duration);
  const seconds = completed.length
    ? completed.reduce((s, r) => s + r.seconds, 0) / completed.length
    : (history?.duration || 0) / 5;
  if (!(seconds > 0 && groups > 0)) return "";
  return `按${completed.length ? "已完成组" : "上次实验"}用时估计，还需约 ${mins(seconds * groups)} 分钟`;
}
const value = (v) => Number(v).toFixed(5);
const gap = (v) => (v > 0 ? "+" : "") + (100 * v).toFixed(2) + "%";

function startButton(batch = "", label = "新建实验", cls = "primary") {
  return `<button data-click="series-prepare" data-id="${batch}" class="${cls}">${icon("play")}${label}</button>`;
}
export function seriesEntry(j) {
  if (!j.series) return "";
  const r = j.series[0];
  return `<div class="series-entry spread"><div><h3>正式实验 · 5 组 × 30 轮</h3>
    <p>${r ? stamp(r) : "使用已验证的环境，对照论文表 1 的测试结果。"}</p></div>
    ${r ? `<a class="primary" href="${url(j.id, r)}">${r.status === "completed" ? "查看对比结果" : live(r) ? "查看训练进度" : "查看并继续"} ${icon("arrow-right")}</a>` : startButton("", "准备正式实验")}</div>`;
}
export async function prepareSeries(job, batch) {
  const id = job.id;
  const path = location.hash;
  const info = await api(`jobs/${id}/series/prepare`, { batch });
  if (location.hash !== path) return;
  const left = 5 - info.completed;
  popup(
    info.resume ? "继续正式实验？" : "开始正式实验？",
    `<p class="series-name">一维正弦回归 · Neural ODE Processes</p>
      <p>${info.resume ? `已记录 ${info.completed} 组。继续前会重新核对记录，未完成的一组从头训练。` : "用 5 个独立随机种子分别训练 30 轮，逐轮对比两种测试取点方式。"}</p>
      <p class="sub">本机 CPU · 训练容器断网 · 不调用模型服务</p>
      ${left ? `<p>${estimate(job, batch, left) || "耗时取决于这台电脑的性能"}。可在每组结束时暂停。请保持工作台服务运行。</p>` : "只需复核并生成报告。"}
      <div class="actions"><button class="secondary" data-click="close">取消</button>
      <button class="primary" data-click="series-start" data-job="${id}" data-id="${batch}" data-ticket="${esc(info.ticket)}">${icon("play")}${info.resume ? "确认继续" : "开始训练"}</button></div>`,
  );
}
function progress(j, r) {
  const paused = r.status === "paused",
    busy = live(r),
    finishing = r.status === "publishing";
  const atEnd = r.epoch === 30 && r.results?.some((t) => t.seed === r.seed);
  const completed = r.completed;
  const activeEpoch = busy && !atEnd && !finishing ? r.epoch : 0;
  const count = completed * 30 + activeEpoch;
  const eta = r.status === "running" && estimate(j, r.id, (150 - count) / 30);
  const note =
    r.status === "pausing"
      ? "暂停请求已收到，当前组训练结束后保存进度。"
      : r.message;
  return `<section class="series-progress">
    <div class="spread"><h2>${names[r.status]} · 已完成 ${completed} / 5 组</h2>
    ${r.status === "running" && completed < 4 ? `<button class="secondary" data-click="series-pause" data-id="${r.id}">本组结束后暂停</button>` : !busy ? startButton(r.id, paused ? "继续训练" : "核对并继续") : ""}</div>
    <progress aria-label="已训练轮数" value="${count}" max="150"></progress>
    <div class="spread"><p role="status">${esc(note)}</p><span class="muted progress-time">${eta ? `<span>${eta}</span>` : ""}<span>${count} / 150 轮</span></span></div>
    ${!busy && !paused ? `<a class="link" href="#/settings/${j.id}">检查运行环境 ${icon("arrow-right")}</a>` : ""}
    <ol class="run-list">${[0, 1, 2, 3, 4]
      .map((seed) => {
        const t = r.results?.find((v) => v.seed === seed),
          now = r.seed === seed && busy && !t;
        return `<li class="${now ? "current" : ""}"><span>第 ${seed + 1} 组</span>
      <span>种子 ${seed}</span><span>${t ? "已完成" : now ? (activeEpoch ? `第 ${activeEpoch} / 30 轮` : "准备中") : seed < completed ? "已核验" : "等待训练"}</span>
      <span>${t ? `10 点 MSE　${value(t.ten)}` : ""}</span><span>${t ? Math.round(t.seconds) + " 秒" : ""}</span></li>`;
      })
      .join("")}</ol></section>`;
}
export function seriesPage(j, r, report) {
  const busy = j.series.some(live);
  return `<div class="experiments">
  <div class="spread series-back"><a href="#/job/${j.id}" class="link">${icon("arrow-left")}单轮试跑与论文</a>
  <div class="row">${j.series.length > 1 ? `<select id="batch-choice" aria-label="选择实验记录">${j.series.map((item) => `<option value="${url(j.id, item)}" ${item.id === r.id ? "selected" : ""}>${stamp(item)}</option>`).join("")}</select>` : ""}
  ${!busy && report ? startButton("", "新建实验", "secondary") : ""}</div></div>
  <div class="series-heading"><h1>一维正弦回归<span>正式实验</span></h1>
  <p>${esc(j.title)}</p>
  <p class="series-meta">${place(r)} · ${when(r.created)} · CPU · 5 组 × 30 轮${report ? ` · 训练共 ${mins(r.duration)} 分钟` : ""}</p></div>
  ${report ? results(j, r, report) : progress(j, r)}</div>`;
}

function results(j, r, d) {
  const link = `/api/jobs/${j.id}/series/${r.id}/`;
  const stat = (key, title) =>
    `<div class="${key}"><dt>${title}</dt><dd>${value(d[key].mean)} <small>± ${value(d[key].sem)}</small></dd><dd>较论文 ${gap(d[key].relative)}</dd></div>`;
  return `<section class="series-finish">
    <div class="spread"><h2>末轮测试误差</h2><span class="muted">MSE 越低越好 · 均值 ± 标准误</span></div>
    <dl class="series-stats">
    <div><dt>论文表 1</dt><dd>${value(d.target)} <small>± 0.00120</small></dd><dd>参考值</dd></div>
    ${stat("ten", "按附录随机取 10 点")}${stat("default", "仓库默认取点")}</dl>
    <p class="sub">每组在同一模型上测试两次。仓库默认取 1 至 10 点并保留首点，附录 G.1 指定随机取 10 点。仅比较这项实验，未判定整篇论文的复现结论。</p>
    </section>
    <section class="series-chart"><div class="spread"><h2>逐轮测试误差</h2>
    <select id="run-choice" aria-label="选择训练组"><option value="-1">5 组平均</option>${d.seeds.map((s, i) => `<option value="${i}">第 ${i + 1} 组 · 种子 ${s}</option>`).join("")}</select></div>
    <div id="readout" aria-live="polite"></div>
    <div id="metric-plot"></div>
    <input type="range" id="epoch-picker" value="30" min="1" max="30" aria-label="查看训练轮次">
    <div id="indices"></div></section>
    <section class="series-table"><h2>每组结果</h2>
    <table><thead><tr><th scope="col">种子</th><th scope="col">随机 10 点</th><th scope="col">仓库默认</th><th scope="col">训练用时</th></tr></thead><tbody>
    ${d.records.map((rows, i) => `<tr><th scope="row">${d.seeds[i]}</th><td>${value(rows.at(-1).ten)}</td><td>${value(rows.at(-1).default)}</td><td>${Math.round(d.seconds[i])} 秒</td></tr>`).join("")}
    </tbody></table></section>
    <section class="series-files"><h2>实验记录</h2>
    <p class="sub">${r.origin === "import" ? "来自已完成的命令行实验，导入时核对了原始文件。" : "本次由工作台在本机启动，已核对原始文件。"}${external(d.paper, "论文原文")} · ${external(d.repository + "/tree/" + d.commit, "作者代码 " + d.commit.slice(0, 7))}</p>
    <div class="actions">${[
      ["csv", "逐轮数据 CSV"],
      ["report", "离线报告"],
      ["evidence", "完整证据包 ZIP"],
    ]
      .map(
        ([type, name]) =>
          `<a class="secondary" href="${link}${type}" download>${icon("download")}${name}</a>`,
      )
      .join("")}</div>
    </section>`;
}

export function plotSeries(data) {
  const plot = $("#metric-plot");
  const choice = $("#run-choice");
  const picker = $("#epoch-picker");
  const keys = ["ten", "default"];
  const average = data.records[0].map((_, i) =>
    Object.fromEntries(
      keys.map((k) => [
        k,
        data.records.reduce((s, record) => s + record[i][k], 0) /
          data.records.length,
      ]),
    ),
  );
  function draw() {
    if (!plot.isConnected) return;
    const rows = data.records[Number(choice.value)] || average;
    const index = Number(picker.value) - 1,
      row = rows[index];
    const w = Math.max(230, plot.clientWidth),
      h = 206;
    const max = Math.max(
      data.target,
      ...rows.flatMap((r) => keys.map((k) => r[k])),
    );
    const ceiling = Math.ceil(max * 20) / 20;
    const x = (i) => 42 + ((w - 59) * i) / (rows.length - 1);
    const y = (v) => h - ((h - 12) * v) / ceiling;
    const path = (k) => rows.map((v, i) => `${x(i)},${y(v[k])}`).join(" ");
    const line = (a, b, c, d, cls = "grid") =>
      `<line class="${cls}" x1="${a}" y1="${b}" x2="${c}" y2="${d}"/>`;
    const tick = (a, b, label, anchor = "middle") =>
      `<text x="${a}" y="${b}" text-anchor="${anchor}">${label}</text>`;
    $("#readout").innerHTML =
      `<b>第 ${index + 1} 轮</b><span class="ten">随机 10 点 ${value(row.ten)}</span><span class="default">仓库默认 ${value(row.default)}</span><span>论文 ${value(data.target)}</span>`;
    plot.innerHTML = `<svg width="100%" height="240" viewBox="0 0 ${w} 240" role="img" aria-label="30 轮测试误差变化，虚线为论文参考值">
    ${[0, 1, 2, 3, 4]
      .map((i) => {
        const v = (ceiling * i) / 4;
        return (
          line(x(0), y(v), x(29), y(v)) +
          tick(35, y(v) + 4, v.toFixed(3), "end")
        );
      })
      .join("")}
    ${(w < 430 ? [0, 9, 19, 29] : [0, 4, 9, 14, 19, 24, 29]).map((i) => tick(x(i), 229, i + 1)).join("")}
    ${line(x(0), y(data.target), x(29), y(data.target), "target")}
    ${line(x(index), 10, x(index), h, "cursor")}
    ${keys.map((k) => `<polyline class="${k}" points="${path(k)}"/><circle class="${k}" cx="${x(index)}" cy="${y(row[k])}" r="4"/>`).join("")}</svg>`;
    $("#indices").textContent = row.ten_indices
      ? `取点编号　随机 10 点 [${row.ten_indices.join(", ")}]　仓库默认 [${row.default_indices.join(", ")}]`
      : "";
  }
  picker.oninput = draw;
  choice.onchange = draw;
  const inspect = (e) => {
    const rect = plot.getBoundingClientRect();
    picker.value =
      1 + Math.round((29 * (e.clientX - rect.left - 42)) / (rect.width - 59));
    draw();
  };
  plot.onclick = inspect;
  plot.onpointermove = (e) => {
    if (e.buttons === 1) inspect(e);
  };
  const resize = new ResizeObserver(() => {
    if (plot.isConnected) draw();
    else resize.disconnect();
  });
  resize.observe(plot);
  draw();
}
