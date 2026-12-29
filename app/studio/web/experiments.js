import { esc, icon, percent } from "./ui.js";
import {runMode, configurationList} from "./queue.js";

function options(j) {
  const p = j.plan;
  return p.experiment_candidates?.length
    ? p.experiment_candidates
    : [{ ...p, candidate_id: "default" }];
}
function describe(j,c){
  const meta=j.experiment_notes?.[c.candidate_id]||{};
  const goal = (c.metrics?.length ? c.metrics : [c.metric || {}])
    .map(m=>[m.name,m.paper_value_text ?? m.paper_value,m.unit].filter(v=>v!=null && v!=="").join(" "))
    .filter(Boolean).join("、");
  return {
    group: meta.group || "实验方案",
    question: meta.task || "材料未说明具体任务",
    goal,
    outputs: c.expected_outputs?.join("、"),
    source:meta.location,
    difference:meta.difference,
    dataset: c.dataset || "计划未指定",

    data: meta.data?.label || "确认实验后核对数据",
    metric:meta.meaning||meta.metric_help,
  };
}
function rows(pairs) {
  return `<dl class="experiment-info">${pairs
    .filter(([, v]) => v)
    .map(([k, v]) => `<dt>${k}</dt><dd>${esc(v)}</dd>`)
    .join("")}</dl>`;
}
function item(j, c, checked, count, readOnly) {
  const x = describe(j, c);
  const subject = [c.dataset].filter(Boolean).join(" · ");
  const heading = `<span><strong>${esc(c.experiment_name)}</strong>
    <span class="study-purpose">${esc(x.question)}${subject ? ` · ${esc(subject)}` : ""}</span></span>`;
  const info = rows([
        ["验证内容", x.question],
        ["预期产出", x.outputs],
        ["数据", x.dataset],
        ["文件核对", x.data],
        ["选择理由",x.difference],
        ["论文报告值", x.goal],
        ["指标含义",x.metric],
        ["依据", x.source],
        [
          "结果比较",
          !x.goal ? "" : `使用本次测量值与论文参考值比较，相对容差 ${percent(j.plan.tolerance_relative)}`,
        ],
      ]);
  const configs = configurationList(c.candidate_id, j.experiment_notes?.[c.candidate_id]?.conditions, null, readOnly);
  if (readOnly) return `<details class="experiment-row plan-record" data-expand="plan-${esc(c.candidate_id)}">
    <summary><span class="experiment-pick">${heading}</span>${icon("chevron-down")}</summary>${configs}${info}</details>`;
  return `<div class="experiment-row">
 <label class="experiment-pick"><input type="${j.queue ? "checkbox" : "radio"}" name="candidate" value="${esc(c.candidate_id)}" ${checked ? "checked" : ""}>
  ${heading}</label>${configs}
  <div class="experiment-controls">
    <details class="experiment-more"><summary>实验说明 ${icon("chevron-down")}</summary>
      ${info}
    </details>
    ${count > 1 ? `<label class="compare-check"><input type="checkbox" name="compare" value="${esc(c.candidate_id)}" aria-label="比较 ${esc(c.experiment_name)}">对比</label>` : ""}
  </div>
 </div>`;
}

export function experimentChoices(j, btn, readOnly = false) {
  const p = j.plan,
    list = options(j);
  const checked =
    list.find((c) => c.candidate_id === p.selected_experiment_id) || list[0];
  const groups = new Map();
  for (const c of list) {
    const { group } = describe(j, c);
    if (!groups.has(group)) groups.set(group, []);
    groups.get(group).push(c);
  }
  const editable = !readOnly && j.prompt.actions.includes("revise");
  const commit =
    j.source === "import" ? "保存所选计划" : "开始复现";
  const effect =
    j.source === "import"
      ? "只保存选择，不执行"
      : "自动准备实验环境、核对数据并运行。使用本机计算资源，可随时停止。";
  const listView = `<div class="spread exp-top"><h2>${readOnly ? "复现计划" : "选择实验"}</h2>
 ${readOnly ? `<span>共 ${list.length} 项实验</span>` : ""}
 ${editable ? `<button class="link" data-click="revise">${icon("sliders-horizontal")}修改计划</button>` : ""}</div>
 ${
   list.length > 3
     ? `<div class="experiment-filters"><label class="search">${icon("search")}<input type="search" placeholder="实验、数据集或指标" id="experiment-query" aria-label="搜索实验"></label>
 <select id="experiment-group" aria-label="研究目的"><option value="">全部目的 · ${list.length}</option>${[...groups].map(([name, cs]) => `<option value="${esc(name)}">${esc(name)} · ${cs.length}</option>`).join("")}</select></div>`
     : ""
 }
 <div id="experiment-list">${[...groups]
   .map(
     ([
       name,
       candidates,
     ]) => `<section class="experiment-group" data-purpose="${esc(name)}">
 ${groups.size > 1 ? `<h3>${esc(name)} <small>${candidates.length}</small></h3>` : ""}
 ${candidates.map((c) => item(j, c, c.candidate_id === checked.candidate_id, list.length, readOnly)).join("")}</section>`,
   )
   .join("")}
 <p class="empty" id="no-experiment" hidden>没有匹配的实验，请调整搜索条件。</p></div>`;
  if (readOnly) return listView;
  return listView + `<div class="experiment-decision">
 ${j.queue ? runMode(j.queue.rows, j.queue.experiment_minutes) : ""}
 <div id="comparison-bar" hidden><span></span><button class="link" type="button" id="compare-now">并排对比 ${icon("arrow-right")}</button><button type="button" id="clear-comparison" class="link">清空</button></div>
 ${j.queue ? `<div class="experiment-run">
   <div id="chosen" aria-live="polite">${chosen(j, checked.candidate_id)}</div>
   <button class="primary" data-click="decide" data-action="approve">${icon("play")}<span>运行选中实验（1）</span></button>
   ${list.length > 1 ? `<button class="secondary" data-click="queue-all">${icon("play")}<span>依次运行全部实验（${list.length}）</span></button>` : ""}
   <small>实验将依次使用本机资源，可随时停止。模型服务可能收费。</small>
 </div>` : `<div class="spread"><div><div id="chosen" aria-live="polite">${chosen(j, checked.candidate_id)}</div><small>${esc(effect)}</small></div>
 ${btn("approve", commit, "primary", "check")}</div>`}</div>`;
}

export function chosen(j, id) {
  const c = options(j).find((x) => x.candidate_id === id);
  return c
    ? `<b>已选　${esc(c.experiment_name)}</b><span>${esc(describe(j, c).data)}</span>`
    : "";
}
export function bindExperiments(j) {
  const list = document.querySelector("#experiment-list");
  if (!list) return;
  const decision = document.querySelector(".experiment-decision");
  const side = document.querySelector(".job aside");
  const desktop = window.matchMedia("(min-width:1061px)");
  const query = document.querySelector("#experiment-query"),
    focus = document.querySelector("#experiment-group");
  const filter = () => {
    const q = query?.value.trim().toLowerCase() || "";
    let hits = 0;
    for (const group of list.querySelectorAll(".experiment-group")) {
      const match = !focus?.value || group.dataset.purpose === focus.value;
      for (const row of group.querySelectorAll(".experiment-row")) {
        row.hidden =
          !match ||
          !row.textContent.toLowerCase().includes(q);
        if (!row.hidden) hits++;
      }
      const visible = group.querySelectorAll(".experiment-row:not([hidden])").length;
      group.hidden = visible === 0;
      const count = group.querySelector("h3 small");
      if (count) count.textContent = visible;
    }
    document.querySelector("#no-experiment").hidden = hits > 0;
    if (!decision) return;
    if (j.queue) {
      const selection = list.querySelectorAll("[name=candidate]:checked");
      const n = selection.length;
      const start = decision.querySelector("[data-action=approve]");
      start.disabled = n === 0;
      start.querySelector("span").textContent = "运行选中实验（" + n + "）";
      decision.querySelector("#chosen").innerHTML =
        n === 1 ? chosen(j, selection[0].value) : `<b>已选 ${n} 项实验</b>`;
      return;
    }
    const hidden = !!list.querySelector(
      ".experiment-row[hidden] input[name=candidate]:checked",
    );
    document.querySelector("[data-action=approve]").disabled = hidden;
    const summary = document.querySelector("#chosen");
    summary.classList.toggle("filtered-out", hidden);
    summary.querySelector("span").textContent = hidden
      ? "已选实验不在筛选结果中，请重新选择或清除筛选"
      : describe(
          j,
          options(j).find(
            (c) =>
              c.candidate_id ===
              list.querySelector("input[name=candidate]:checked").value,
          ),
        ).data;
  };
  query?.addEventListener("input", filter);
  focus?.addEventListener("change", filter);
  if (!decision) return;
  const controls = [...list.querySelectorAll("[name=compare]")];
  const bar = document.querySelector("#comparison-bar");
  const compare = document.querySelector("#compare-now");
  const checked = () => controls.filter((el) => el.checked);
  function position(last) {
    const current = list
      .querySelector("input[name=candidate]:checked")
      ?.closest(".experiment-row");
    if (desktop.matches) {
      side.prepend(decision);
      decision.prepend(bar);
    } else {
      if (!current || current.hidden) list.before(decision);
      else current.after(decision);
      const row =
        last?.closest(".experiment-row") ||
        checked().at(-1)?.closest(".experiment-row");
      if (row && !row.hidden && !bar.hidden) row.after(bar);
      else decision.prepend(bar);
    }
  }
  position();
  const resize = () => {
    if (!list.isConnected) desktop.removeEventListener("change", resize);
    else position();
  };
  desktop.addEventListener("change", resize);
  query?.addEventListener("input", () => position());
  focus?.addEventListener("change", () => position());
  const update = () => {
    const n = checked().length;
    bar.hidden = n === 0;
    bar.querySelector("span").textContent =
      n === 1 ? "已选 1 项，再选一项对比" : "已选 2 项";
    compare.disabled = n !== 2;
    controls.forEach((el) => {
      el.disabled = !el.checked && n === 2;
    });
  };
  list.addEventListener("change", (e) => {
    if (e.target.name === "compare") update();
    if (e.target.name === "candidate") filter();
    position(e.target);
  });
  document.querySelector("#clear-comparison").onclick = () => {
    controls.forEach((el) => (el.checked = false));
    update();
  };
  compare.onclick = () => {
    const candidates = checked().map((el) =>
      options(j).find((c) => c.candidate_id === el.value),
    );
    if (candidates.length !== 2) return;
    const dialog = document.querySelector("#dialog");
    const data = candidates.map((c) => ({
      ...describe(j, c),
      name: c.experiment_name,
    }));
    const fields = [
      ["实验", "name"],
      ["验证问题", "question"],
      ["预期产出","outputs"],
      ["数据", "dataset"],
      ["选择理由", "difference"],
      ["论文报告值", "goal"],
      ["衡量方式", "metric"],
      ["数据准备", "data"],
    ];
    dialog.innerHTML = `<div class="spread"><h2 id="dialog-title">对比实验</h2><button class="tool" data-click="close" aria-label="关闭">${icon("x")}</button></div>
   <div class="experiment-matrix">${fields.map(([label, key]) => `<b>${label}</b>${data.map((d) => `<div>${esc(d[key] || "计划未说明")}</div>`).join("")}`).join("")}
   ${candidates.map((c, i) => `<button type="button" data-option="${i}" class="secondary">选择第 ${i + 1} 项</button>`).join("")}</div>`;
    dialog.querySelectorAll("[data-option]").forEach((button) => {
      button.onclick = () => {
        const target = checked()
          [Number(button.dataset.option)].closest(".experiment-row")
          .querySelector("[name=candidate]");
        if (query) query.value = "";
        if (focus) focus.value = "";
        dialog.close();
        target.checked = true;
        target.dispatchEvent(new Event("change", { bubbles: true }));
        target.focus();
      };
    });
    dialog.showModal();
  };
}
