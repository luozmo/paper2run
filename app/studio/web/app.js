import { $, esc, icon, api, active, popup, notify } from "./ui.js";
import {
  home,
  historyPage,
  filtered,
  environment,
  evaluation,
  casePage,
} from "./home.js";
import { jobPage, selected } from "./task.js";

let data,
  job,
  timer,
  busy = false,
  epoch = 0;
const modal = $("#dialog"),
  page = $("#main"),
  file = $("#file");
async function route(refresh = false) {
  const token = ++epoch;
  clearTimeout(timer);
  const [, path = "home", id] = location.hash.split("/");
  const name = path || "home";
  const jobRoute = name === "job";
  const mainNav = jobRoute ? "history" : name;
  for (const nav of document.querySelectorAll("nav a")) {
    if (nav.dataset.route === mainNav) nav.setAttribute("aria-current", "page");
    else nav.removeAttribute("aria-current");
  }
  try {
    if (!data || !jobRoute) {
      const received = await api("home");
      if (token !== epoch) return;
      data = received;
    }
    if (jobRoute) {
      const j = await api("jobs/" + id);
      if (token !== epoch) return;
      if (refresh && job?.id === id && job.version === j.version) return;
      if (job?.prompt?.id !== j.prompt?.id) modal.close();
      job = j;
      page.innerHTML = jobPage(j);
      document.title = j.title + " · Paper2Run";
    } else {
      job = null;
      page.innerHTML =
        name === "evaluation"
          ? id
            ? casePage(data, id)
            : evaluation(data)
          : name === "history"
            ? historyPage(data)
            : home(data);
      document.title =
        (page.querySelector("h1")?.textContent || "工作台") + " · Paper2Run";
    }
    if (!refresh) {
      page.focus({ preventScroll: true });
      scrollTo(0, 0);
    }
  } catch (e) {
    if (token !== epoch) return;
    page.innerHTML = `<div class="empty"><h2>暂时无法打开</h2><p>${esc(e.message)}</p><button data-click="retry" class="secondary">${icon("rotate-ccw")}重试</button> <a class="link" href="#/">工作台</a></div>`;
    job = null;
  } finally {
    if (token === epoch && job && active(job))
      timer = setTimeout(
        () => route(true),
        job.status === "waiting" ? 2200 : 680,
      );
  }
}
function askForm(kind) {
  let title,
    fields,
    submit,
    action = kind;
  if (kind === "manual" || kind === "rename") {
    const manual = kind === "manual";
    title = manual ? "指定 GitHub 仓库" : "校正论文标题";
    fields = `<label>${manual ? "公开仓库地址" : "论文标题"}<input name="value" type="${manual ? "url" : "text"}" maxlength="320" required autofocus placeholder="${manual ? "https://github.com/owner/repo" : ""}" value="${manual ? "" : esc(job.title)}"></label>`;
    submit = manual ? "加入候选" : "保存标题";
  } else if (kind === "revise") {
    const local = job.source === "quartet";
    title = local ? "调整指标与容差" : "修改计划";
    fields = local
      ? `<label>比较指标<select name="metric"><option value="slope">回归斜率</option><option value="r2" ${job.plan.metric.name.includes("R²") ? "selected" : ""}>决定系数 R²</option></select></label>
 <label>相对容差（%）<input required name="percent" type="number" min="0.001" max="25" step="any" value="${Number((job.plan.tolerance_relative * 100).toPrecision(8))}"></label>
 <small>范围 0.001% 至 25%。容差是本地评测约定，原文未指定。</small>`
      : `<label>修改意见<textarea required name="value" rows="5" maxlength="3000" autofocus></textarea></label>`;
    submit = local ? "更新计划" : "重新生成";
  } else {
    title = "停止当前任务？";
    fields = `<p>已完成的记录将保留。正在运行的外部操作可能需要等到当前步骤结束。</p>`;
    submit = "确认停止";
  }
  popup(
    title,
    `<form data-action="${action}">${fields}<div class="actions"><button class="secondary" type="button" data-click="close">取消</button><button class="primary" type="submit">${submit}</button></div></form>`,
  );
}
async function perform(fn) {
  if (busy) return;
  busy = true;
  const pressed = document.activeElement;
  const old = pressed?.innerHTML;
  const show = pressed?.matches("button.primary, button[data-click=decide]");
  if (show) {
    pressed.disabled = true;
    pressed.textContent = "提交中…";
  }
  document.body.setAttribute("aria-busy", "true");
  try {
    await fn();
  } catch (e) {
    notify(e.message);
  } finally {
    if (show && pressed.isConnected) {
      pressed.innerHTML = old;
      pressed.disabled = false;
    }
    busy = false;
    document.body.removeAttribute("aria-busy");
  }
}
async function decide(action, value = "") {
  const current = job;
  const stop = action === "stop";
  await api("jobs/" + current.id + "/" + (stop ? "stop" : "decide"), {
    prompt: current.prompt?.id,
    action,
    value,
  });
  modal.close();
  if (job?.id === current.id) await route();
}
async function create(kind, body = {}) {
  const { id } = await api(
    kind.startsWith("sample/") ? kind : "jobs/" + kind,
    body,
  );
  location.hash = "/job/" + id;
}
function upload(input, kind) {
  if (!input) return;
  if (kind === "dataset") {
    if (input.size > 64 * 1024 * 1024)
      return notify("数据文件不能超过 64 MB。");
    return perform(async () => {
      await api(file.dataset.destination, input);
      await route(true);
    });
  }
  if (kind === "import" && input.size > 5242880)
    return notify("记录大小不能超过 5 MB。");
  if (kind !== "import" && input.size > 33554432)
    return notify("PDF 不能超过 32 MB。");
  perform(() => create(kind, input));
}
document.addEventListener("click", (e) => {
  const el = e.target.closest("[data-click]");
  if (!el) return;
  const action = el.dataset.click;
  if (action === "close") return modal.close();
  if (action === "retry") return route();
  if (action === "restart") return perform(() => create(job.id + "/restart"));
  if (action === "environment") return environment(data.capacity);
  if (action === "dataset") {
    file.accept = "";
    file.dataset.kind = "dataset";
    file.dataset.destination = "jobs/" + job.id + "/dataset/" + job.prompt.id;
    file.value = "";
    file.click();
    return;
  }
  if (action === "pdf" || action === "import") {
    file.accept = action === "pdf" ? ".pdf" : ".json";
    file.dataset.kind = action === "pdf" && $("#dsh")?.checked ? "dsh" : action;
    file.value = "";
    file.click();
    return;
  }
  if (["stop", "manual", "rename", "revise"].includes(action))
    return askForm(action);
  if (action === "decide") {
    const a = el.dataset.action;
    let value = "";
    if (["choose", "approve"].includes(a))
      value = $('[name="candidate"]:checked')?.value;
    if (a === "answer") value = $("#reply").value;
    return perform(() => decide(a, value));
  }
  if (action === "quartet" || action === "sample")
    perform(() =>
      create(action === "quartet" ? action : "sample/" + el.dataset.id),
    );
});
modal.addEventListener("submit", (e) => {
  e.preventDefault();
  const values = Object.fromEntries(new FormData(e.target));
  perform(() =>
    decide(
      e.target.dataset.action,
      values.metric ? values.metric + "/" + values.percent : values.value,
    ),
  );
});
file.addEventListener("change", () => upload(file.files[0], file.dataset.kind));
document.addEventListener("change", (e) => {
  if (e.target.name === "candidate" && $("#chosen")) {
    $("#chosen").innerHTML = selected(job, e.target.value);
    if (job.source === "quartet") {
      sessionStorage.setItem("series." + job.id, e.target.value);
      $('[data-action="approve"]').innerHTML =
        "确认并运行 " + esc(e.target.value) + icon("play");
    }
  }
});
document.addEventListener("input", (e) => {
  if (e.target.matches("#filter,#query"))
    $("#records").innerHTML = filtered(
      data.jobs,
      $("#query").value,
      $("#filter").value,
    );
});
for (const ev of ["dragover", "dragleave", "drop"])
  document.addEventListener(ev, (e) => {
    e.preventDefault();
    const area = $("#drop");
    if (!area) return;
    area.classList.toggle("drag", ev === "dragover");
    if (ev === "drop") {
      if (e.dataTransfer.files.length !== 1)
        return notify("请每次选择一篇论文。");
      upload(e.dataTransfer.files[0], $("#dsh")?.checked ? "dsh" : "pdf");
    }
  });
window.addEventListener("hashchange", () => {
  modal.close();
  route();
});
route();
