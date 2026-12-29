import { $, esc, icon, api, active, popup, notify, when } from "./ui.js";
import { home, historyPage, filtered } from "./home.js";
import { settings, permission } from "./settings.js";
import { bindModel } from "./models.js";
import { bindReport, bindRepos } from "./reading.js";
import { bindExperiments, chosen } from "./experiments.js";
import { configurationChoices, restoreConfigurations, rememberSelection, restoreSelection, updateSelection } from "./queue.js";
import { jobPage } from "./task.js";

let data,
  job,
  timer,
  busy = false,
  epoch = 0;
let pendingEnvironment = "";
async function resumeEnvironment(id) {
  if (!/^[a-f0-9]{16}$/.test(id)) return;
  const saved = await api("jobs/" + id);
  if (location.hash !== "#/settings/" + id + "/engine") return;
  if (
    !active(saved) &&
    ["execution", "build"].includes(saved.checkpoint) &&
    !saved.result
  ) {
    await api("jobs/" + id + "/resume", {
      version: saved.version,
    });
  }
  if (location.hash === "#/settings/" + id + "/engine")
    location.hash = "/job/" + id;
}
const modal = $("#dialog"),
  page = $("#main"),
  file = $("#file");
let planDraft;
function rememberPlan() {
  if (!job || !page.querySelector("#experiment-list")) return;
  const checked = name => Array.from(page.querySelectorAll(`[name=${name}]:checked`), el => el.value);
  planDraft = {
    id: job.id, revision: job.revision, prompt: job.prompt?.id,
    candidates: checked("candidate"), compare: checked("compare"), choices: configurationChoices(),
    inputs: ["experiment-query","experiment-group","run-mode","experiment-minutes"]
      .map(id => [id, document.getElementById(id)?.value]),
  };
}
function restorePlan(j) {
  if (!planDraft || planDraft.id !== j.id || planDraft.revision !== j.revision ||
      planDraft.prompt !== j.prompt?.id || !page.querySelector("#experiment-list")) return;
  for (const [id,value] of planDraft.inputs) {
    const input = document.getElementById(id);
    if (input && value != null) input.value = value;
  }
  for (const el of page.querySelectorAll("[name=candidate],[name=compare]"))
    el.checked = (el.name === "compare" ? planDraft.compare : planDraft.candidates).includes(el.value);
  restoreConfigurations(planDraft.choices);
  for (const selector of ["#experiment-query", "[name=candidate]", "[name=compare]"])
    page.querySelector(selector)?.dispatchEvent(new Event(selector.startsWith("#") ? "input" : "change", {bubbles:true}));
}
async function route(refresh = false) {
  const token = ++epoch;
  clearTimeout(timer);
  const [, path = "home", id, batch] = location.hash.split("/");
  const name = path || "home";
  const jobRoute = name === "job";
  const mainNav = jobRoute ? "history" : name;
  const settingsLink = $('a[data-route="settings"]');
  settingsLink.href = jobRoute ? "#/settings/" + id : "#/settings";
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
      if (!/^[a-f0-9]{16}$/.test(id)) throw Error("无效的任务编号。");
      const j = await api("jobs/" + id + (batch === "environment" ? "?view=environment" : ""));
      if (token !== epoch || (refresh && job?.id === id && job.version === j.version)) return;
      if (job?.prompt?.id !== j.prompt?.id) modal.close();
      if (job?.id === id && job.version > j.version) return;
      if (refresh) rememberPlan();
      job = j;
      {
        const needsSetup = ["analysis", "environment", "review", "build", "execution"]
          .includes(j.checkpoint);
        const capabilities = !active(j) && (needsSetup || j.queue)
          ? await api("setup")
          : null;
        if (token !== epoch) return;
        const expanded = refresh && new Map(Array.from(
          page.querySelectorAll("details[data-expand]"), el => [el.dataset.expand, el.open]
        ));
        const reader = refresh && page.querySelector("#report-reader");
        page.innerHTML = jobPage(j, capabilities, batch);
        if (expanded?.size) {
          for (const el of page.querySelectorAll("details[data-expand]"))
            if (expanded.has(el.dataset.expand)) el.open = expanded.get(el.dataset.expand);
        }
        bindRepos();
        bindExperiments(j);
        restorePlan(j);
        restoreSelection(j.id);
        updateSelection();
        if (reader && reader.childElementCount && reader.querySelector("details,.report-overview"))
          page.querySelector("#report-reader")?.replaceWith(reader);
        else void bindReport(j);
        document.title = j.title + " · Paper2Run";
      }
    } else {
      job = null;
      if (name === "settings") {
        const info = await api("setup" + (refresh ? "" : "/check"));
        if (token !== epoch) return;
        page.innerHTML = settings(info, data.capacity, id, batch);
        bindModel({ ...info.model, busy: info.last.running }, route, perform);
        if (info.last.running) timer = setTimeout(() => route(true), 1200);
        else if (pendingEnvironment === location.hash && batch === "engine") {
          pendingEnvironment = "";
          if (info.last.ok && info.system.ready)
            return await resumeEnvironment(id);
        }
      } else
        page.innerHTML = name === "history" ? historyPage(data) : home(data);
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
    if (
      token === epoch &&
      job &&
      active(job)
    )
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
    title = "修改计划";
    fields = `<label>修改意见<textarea required name="value" rows="5" maxlength="3000" autofocus></textarea></label><p class="sub">重新生成将调用模型，可能产生费用。</p>`;
    submit = "重新生成";
  } else {
    title = "停止当前任务？";
    fields = `<p>已完成的记录将保留。已发送的请求仍可能计费。</p>`;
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
  const show = pressed?.matches(
    "button.primary, button[data-click=decide],button[data-click=configure],button[data-click=check-setup]",
  );
  if (show) {
    pressed.disabled = true;
    pressed.textContent =
      pressed.dataset.click === "configure" ||
      pressed.dataset.click === "check-setup"
        ? "正在检查…"
        : "提交中…";
  }
  document.body.setAttribute("aria-busy", "true");
  try {
    await fn();
  } catch (e) {
    if (
      ["configure", "approve-setup", "check-setup"].includes(
        pressed?.dataset.click,
      ) &&
      location.hash.startsWith("#/settings")
    ) {
      modal.close();
      await route();
      const notice = document.createElement("div");
      notice.className = "note warn";
      notice.setAttribute("role", "alert");
      notice.textContent = e.message;
      page.querySelector(".page-title")?.after(notice);
    } else if (modal.open) {
      let warning = modal.querySelector(".error");
      if (!warning) {
        warning = document.createElement("p");
        warning.className = "error";
        modal.append(warning);
      }
      warning.textContent = e.message;
    } else notify(e.message);
  } finally {
    if (show && pressed.isConnected) {
      pressed.innerHTML = old;
      pressed.disabled = false;
    }
    busy = false;
    document.body.removeAttribute("aria-busy");
  }
}
async function decide(action, value = "", experiments) {
  const current = job;
  const stop = action === "stop";
  if (stop) modal.querySelector("button[type=submit]").textContent = "正在停止…";
  const receipt = await api("jobs/" + current.id + "/" + (stop ? "stop" : "decide"), {
    run_id: current.run_id,
    prompt: current.prompt?.id,
    experiments,
    conditions: experiments ? configurationChoices(experiments) : undefined,
    mode: document.querySelector("#run-mode")?.value,
    experiment_minutes: Number(document.querySelector("#experiment-minutes")?.value) || undefined,
    action,
    value,
  });
  modal.close();
  if (stop && job?.run_id === receipt.run_id) job = {...job, ...receipt, prompt:null};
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
  if (kind === "package") {
    if (input.size !== 619714480)
      return notify("安装包大小与官方版本不符。请选择 4.103.0 x64 安装包。");
    return perform(async () => {
      notify("正在本机验证安装包…");
      await api("setup/package", input, {
        "X-Paper2Run-Volume": file.dataset.target,
      });
      await route(true);
      notify("安装包已通过校验，尚未安装。");
    });
  }
  if (kind === "dataset") {
    if (input.size > 64 * 1024 * 1024)
      return notify("数据文件不能超过 64 MB。");
    return perform(async () => {
      const selected = [...file.files];
      for (const entry of selected) {
        await api(file.dataset.destination,entry,{"X-Data-Name":encodeURIComponent(entry.name)});
      }
      await decide("recheck");
    });
  }
  if (kind === "import" && input.size > 5242880)
    return notify("记录大小不能超过 5 MB。");
  if (kind !== "import" && input.size > 33554432)
    return notify("PDF 不能超过 32 MB。");
  perform(() => create(kind, input));
}
document.addEventListener("click", (e) => {
  if (job && e.target.closest("[data-model-link]")) rememberSelection(job.id);
  const el = e.target.closest("[data-click]");
  if (!el) return;
  const action = el.dataset.click;
  if (action?.startsWith("queue-")) {
    const all = action === "queue-all";
    const ids = all ? job.queue.rows.filter(x => x.status !== "done").map(x => x.id)
      : el.dataset.id ? [el.dataset.id]
      : Array.from(document.querySelectorAll("[name=queue-pick]:checked"), x => x.value);
    const op = all || action === "queue-one" || action === "queue-complete" ? "start" : action.slice(6);
    if (["start", "restart"].includes(op) && !ids.length) return notify("请先选择未完成的实验。");
    if (job.prompt?.actions?.includes("approve")) return perform(() => decide("approve", ids[0], ids));
    return perform(async () => {
      const service_revision = op === "remove" ? undefined : el.dataset.service || document.querySelector(".queue")?.dataset.service;
      const mode = action === "queue-complete" ? "paper" : document.querySelector("#run-mode")?.value;
      const experiment_minutes = Number(document.querySelector("#experiment-minutes")?.value) || undefined;
      const conditions = op === "start" && action !== "queue-complete" ? configurationChoices(ids) : undefined;
      await api("jobs/" + job.id + "/queue", {action:op, ids, mode, conditions, experiment_minutes, version:job.version, service_revision});
      if (["start", "resume", "restart"].includes(op) && location.hash === "#/job/" + job.id + "/run")
        history.replaceState(null, "", "#/job/" + job.id);
      await route();
      if (op === "remove") notify("已移出本轮，已有实验进度保留。");
    });
  }
  if (action === "close") return modal.close();
  if (action === "retry") return route();
  if (action === "restore") {
    return popup(
      "接续旧任务",
      `<p class="question">选择包含 Start.cmd 的原工作台文件夹。可接续已保存的任务，也可从等待执行确认的第 4 步继续。</p>
      <p class="sub">请只选择自己信任的工作台。复制后请在新版中继续，避免两个窗口同时运行同一实验。</p>
      <div class="actions"><button class="secondary" data-click="close">取消</button><button class="primary" data-click="restore-choose">${icon("folder-open")}选择旧版目录</button></div>`,
    );
  }
  if (action === "restore-choose")
    return perform(async () => {
      const result = await api("restore/choose", {});
      if (!modal.open || result.cancelled) return;
      const labels = {
        analysis: "仓库分析",
        review: "实验选择",
        environment: "环境方案",
        build: "环境构建",
        execution: "第 4 步 · 核对数据与运行",
      };
      popup(
        "选择要接续的任务",
        `<p class="sub">${result.rows.length ? "只复制所选任务。不会复制模型设置、启动构建或产生模型费用。" : "没有可接续的已暂停任务。请核对目录及原任务状态。"}</p>
      <div class="restore-rows">${result.rows
        .map(
          (
            r,
          ) => `<button type="button" data-click="restore-copy" data-ticket="${esc(r.ticket)}">
      <span><b>${esc(r.title)}</b><small>${esc(when(r.updated))} · ${labels[r.checkpoint]}</small></span>
      <span class="link">${r.exists ? "打开已有副本" : "复制并打开"} ${icon("arrow-right")}</span></button>`,
        )
        .join("")}</div>
      <div class="actions"><button class="secondary" data-click="close">取消</button><button class="secondary" data-click="restore-choose">重选目录</button></div>`,
      );
    });
  if (action === "restore-copy")
    return perform(async () => {
      el.textContent = "正在核验并复制…";
      el.disabled = true;
      try {
        const result = await api("restore/apply", {
          ticket: el.dataset.ticket,
        });
        if (!modal.open) return;
        modal.close();
        location.hash = "/job/" + result.id;
      } catch (e) {
        el.textContent = "复制未完成，请重选目录";
        throw e;
      }
    });
  if (action === "restart") return perform(() => create(job.id + "/restart"));
  if (action === "default-storage") return saveDrives(null);
  if (action === "check-setup") return perform(() => route());
  if (action === "resume-environment")
    return perform(() => resumeEnvironment(el.dataset.id));
  if (action === "configure") return perform(() => permission(el.dataset.id));
  if (action === "approve-setup")
    return perform(async () => {
      await api("setup/confirm", {
        action: el.dataset.id,
        ticket: el.dataset.ticket,
      });
      if (location.hash.endsWith("/engine")) pendingEnvironment = location.hash;
      modal.close();
      await route(true);
    });
  if (action === "resume" || action === "continue-experiment")
    return perform(async () => {
      await api("jobs/" + job.id + "/resume", {
        version: job.version,
        start_experiment: action === "continue-experiment",
      });
      await route();
    });
  if (action === "package") {
    file.multiple = false;
    file.accept = ".exe";
    file.dataset.kind = "package";
    file.dataset.target = el.dataset.target;
    file.value = "";
    file.click();
    return;
  }
  if (action === "dataset") {
    file.accept = "";
    file.multiple = !job.execution.data_check.can_upload;
    file.dataset.kind = "dataset";
    file.dataset.destination = "jobs/" + job.id + "/dataset/" + job.prompt.id;
    file.value = "";
    file.click();
    return;
  }
  if (action === "pdf" || action === "import") {
    file.multiple = false;
    file.accept = action === "pdf" ? ".pdf" : ".json";
    file.dataset.kind = action;
    file.value = "";
    file.click();
    return;
  }
  if (["stop", "manual", "rename", "revise"].includes(action))
    return askForm(action);
  if (action === "decide") {
    const a = el.dataset.action;
    if (a === "approve" && job.queue) {
      const ids = Array.from(document.querySelectorAll("[name=candidate]:checked"), x => x.value);
      if (!ids.length) return notify("请先选择实验。");
      return perform(() => decide(a, ids[0], ids));
    }
    let value = "";
    if (["choose", "approve", "entry"].includes(a))
      value = $('[name="candidate"]:checked')?.value;
    if (a === "entry" && !value) return notify("请先选定实验入口。");
    if (a === "answer") value = $("#reply").value;
    return perform(() => decide(a, value));
  }
  if (action === "sample")
    return perform(() => create("sample/" + el.dataset.id));
});
modal.addEventListener("submit", (e) => {
  e.preventDefault();
  const values = Object.fromEntries(new FormData(e.target));
  perform(() => decide(e.target.dataset.action, values.value));
});
file.addEventListener("change", () => upload(file.files[0], file.dataset.kind));
document.addEventListener("change", (e) => {
  if (e.target.name === "queue-pick") updateSelection();
  if (e.target.name === "config") {
    const list = e.target.closest(".configuration-list");
    const choices = configurationChoices([list.dataset.group]);
    if (!choices[list.dataset.group].length) {
      e.target.checked = true;
      notify("至少保留一种配置。取消整项请取消勾选实验。");
    } else {
      restoreConfigurations(choices);
      const pick = list.parentElement.querySelector("[name=candidate],[name=queue-pick]");
      if (pick && !pick.checked) pick.click();
    }
  }
  if (e.target.id === "batch-choice") location.hash = e.target.value;
  if (e.target.closest("#storage-form")) {
    const form = $("#storage-form");
    for (const option of form.querySelectorAll("select")) {
      const hint = option.parentNode.querySelector("small");
      hint.textContent = option.value + hint.textContent.slice(2);
    }
    for (const control of document.querySelectorAll(
      '[data-click="configure"],[data-click="package"]',
    ))
      control.disabled = true;
    const budget = $(".budget");
    if (budget) budget.innerHTML = "<b>保存位置后将重新计算所需空间。</b>";
    return;
  }
  if (e.target.name === "candidate" && !job?.queue && $("#chosen")) {
    $("#chosen").innerHTML = chosen(job, e.target.value);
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
      upload(e.dataTransfer.files[0], "pdf");
    }
  });
window.addEventListener("hashchange", () => {
  if (job && location.hash.startsWith("#/job/" + job.id)) {
    if (page.querySelector(".queue-execution")) rememberSelection(job.id);
    rememberPlan();
  }
  $("#feedback").hidden = true;
  pendingEnvironment = "";
  modal.close();
  route();
});
route();
function saveDrives(drives) {
  return perform(async () => {
    await api("setup/storage", { drives });
    await route(true);
    notify("位置已保存，并已重新检查容量。未启动安装。");
  });
}
document.addEventListener("submit", (e) => {
  if (e.target.id !== "storage-form") return;
  e.preventDefault();
  saveDrives(Object.fromEntries(new FormData(e.target)));
});
