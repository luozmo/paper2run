import { esc, icon, percent } from "./ui.js";

function options(j) {
  const p = j.plan;
  return p.experiment_candidates?.length
    ? p.experiment_candidates
    : [{ ...p, candidate_id: "default" }];
}
const sourceName = {
  local: "本地文件",
  download: "联网下载",
  repository: "由仓库提供",
};
function describe(j, c) {
  const p = j.plan;
  const meta = j.experiment_notes?.[c.candidate_id] || {};
  const data =
    c.dataset_plan ?? (c.dataset === p.dataset ? p.dataset_plan : null);
  const metric = c.metric || {};
  const source = (metric.evidence || [])
    .map((e) =>
      [e.page ? "第 " + e.page + " 页" : "", e.locator, e.quote]
        .filter(Boolean)
        .join(" · "),
    )
    .join("\n");
  const goal = [
    metric.name,
    metric.paper_value_text ?? metric.paper_value,
    metric.unit,
  ]
    .filter((x) => x != null && x !== "")
    .join(" ");
  return {
    group: meta.group || "实验方案",
    question: meta.question || "核对所选实验的论文指标",
    goal,
    source,
    dataset: c.dataset || "计划未指定",
    config: [c.model, c.configuration].filter(Boolean).join(" · "),
    data: meta.data?.label || sourceName[data?.mode] || "待核对",
    metric: meta.metric_help,
    files: meta.data?.files || [],
    missing: meta.data?.missing || [],
    requirements: [...(c.risks || []), ...(p.requires_human_approval || [])],
    reason: c.recommendation_reason || p.selection_reason,
  };
}
function rows(pairs) {
  return `<dl class="experiment-info">${pairs
    .filter(([, v]) => v)
    .map(([k, v]) => `<dt>${k}</dt><dd>${esc(v)}</dd>`)
    .join("")}</dl>`;
}
function item(j, c, checked, count) {
  const x = describe(j, c);
  const subject = [c.dataset, c.model].filter(Boolean).join(" · ");
  return `<div class="experiment-row">
 <label class="experiment-pick"><input type="radio" name="candidate" value="${esc(c.candidate_id)}" ${checked ? "checked" : ""}>
  <span><strong>${esc(c.experiment_name)}</strong>
    <span class="study-purpose">${esc(x.question)}${subject ? ` · ${esc(subject)}` : ""}</span>
    <span class="study-metric">论文目标　${esc(x.goal)}${x.metric ? " · " + esc(x.metric) : ""}</span>
  </span></label>
  <div class="experiment-controls">
    <details class="experiment-more"><summary>实验说明 ${icon("chevron-down")}</summary>
      ${rows([
        ["验证内容", x.question],
        ["数据", x.dataset],
        ["文件核对", x.data],
        ["模型与配置", x.config],
        ["依据", x.source],
        [
          "结果比较",
          j.trial
            ? "仅验证单轮流程"
            : `使用本次测量值与论文参考值比较，相对容差 ${percent(j.plan.tolerance_relative)}`,
        ],
      ])}
      <details class="technical"><summary>计划依据与技术细节 ${icon("chevron-down")}</summary>
      ${rows([
        ["方案依据", x.reason],
        ["仓库文件", x.files.join("\n")],
        ["未找到", x.missing.join("\n")],
        ["待核实条件", x.requirements.join("\n")],
      ])}</details>
    </details>
    ${count > 1 ? `<label class="compare-check"><input type="checkbox" name="compare" value="${esc(c.candidate_id)}" aria-label="比较 ${esc(c.experiment_name)}">对比</label>` : ""}
  </div>
 </div>`;
}

export function experimentChoices(j, btn) {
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
  const editable = j.prompt.actions.includes("revise");
  const commit =
    j.source === "import" ? "保存所选计划" : j.trial ? "确认实验" : "确认实验";
  const effect =
    j.source === "import"
      ? "只保存选择，不执行"
      : j.trial
        ? "下一步核对本机环境"
        : "下一步检查本机条件，生成环境方案前另行确认";
  return `<div class="spread exp-top"><h2>${j.trial ? "确认单轮试跑" : "选择实验"}</h2>
 ${editable ? `<button class="link" data-click="revise">${icon("sliders-horizontal")}修改计划</button>` : ""}</div>
 ${j.trial ? `<p class="sub">预设计划 · 只验证一轮训练与测试，不调用模型。</p>` : ""}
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
 ${candidates.map((c) => item(j, c, c.candidate_id === checked.candidate_id, list.length)).join("")}</section>`,
   )
   .join("")}
 <p class="empty" id="no-experiment" hidden>没有匹配的实验，请调整搜索条件。</p></div>
 <details class="plan-method"><summary>计划与判据 ${icon("chevron-down")}</summary>
 ${rows([
   ["容差依据", p.tolerance_reason],
   ["成功条件", p.success_definition],
   ["计划步骤", p.steps.map((s) => s.goal).join("\n")],
 ])}</details>
 <div class="experiment-decision">
 <div id="comparison-bar" hidden><span></span><button class="link" type="button" id="compare-now">并排对比 ${icon("arrow-right")}</button><button type="button" id="clear-comparison" class="link">清空</button></div>
 <div class="spread"><div><div id="chosen" aria-live="polite">${chosen(j, checked.candidate_id)}</div><small>${esc(effect)}</small></div>
 ${btn("approve", commit, "primary", "check")}</div></div>`;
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
          !row
            .querySelector(".experiment-pick")
            .textContent.toLowerCase()
            .includes(q);
        if (!row.hidden) hits++;
      }
      group.hidden = !group.querySelector(".experiment-row:not([hidden])");
    }
    document.querySelector("#no-experiment").hidden = hits > 0;
    const hidden = !!list.querySelector(
      ".experiment-row[hidden] input[name=candidate]:checked",
    );
    document.querySelector("[data-action=approve]").disabled = hidden;
    const chosen = document.querySelector("#chosen");
    chosen.classList.toggle("filtered-out", hidden);
    chosen.querySelector("span").textContent = hidden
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
  const controls = [...list.querySelectorAll("[name=compare]")];
  const bar = document.querySelector("#comparison-bar");
  const compare = document.querySelector("#compare-now");
  const checked = () => controls.filter((el) => el.checked);
  function position(last) {
    const current = list
      .querySelector("input[name=candidate]:checked")
      .closest(".experiment-row");
    if (desktop.matches) {
      side.prepend(decision);
      decision.prepend(bar);
    } else {
      if (current.hidden) list.before(decision);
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
      ["数据", "dataset"],
      ["模型与配置", "config"],
      ["论文目标", "goal"],
      ["衡量方式", "metric"],
      ["本地数据", "data"],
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
