import { $, esc, icon, api, active, popup, notify } from "./ui.js";
import { home, historyPage, filtered } from "./home.js";
import { settings, permission } from "./settings.js";
import { bindModel } from "./models.js";
import { jobPage, selected } from "./task.js";
import { live, seriesPage, prepareSeries, plotSeries } from "./series.js";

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
  const [, path = "home", id, batch] = location.hash.split("/");
  const name = path || "home";
  const jobRoute = name === "job" || name === "series";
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
      const polling = refresh && name === "series" && job?.id === id
        && job.series?.some((r) => r.id === batch);
      const update = polling ? await api(`jobs/${id}/series/${batch}`) : null;
      const j = update
        ? {...job, series: job.series.map((r) => r.id === batch ? update.batch : r)}
        : await api("jobs/" + id);
      if (token !== epoch) return;
      if (update && job.series.find((r) => r.id === batch).version === update.batch.version) return;
      if (!update && refresh && job?.id === id && job.version === j.version &&
        job.series?.[0]?.version===j.series?.[0]?.version && job.series?.[0]?.id===j.series?.[0]?.id) return;
      if (job?.prompt?.id !== j.prompt?.id) modal.close();
      job = j;
      if(name==="series"){
        const record=j.series?.find(r=>r.id===batch);
        if(!record)throw Error("未找到此实验，请从任务记录重新打开。");
        const detail=record.status==="completed"?(update || await api(`jobs/${id}/series/${batch}`)):null;
        if(token!==epoch)return;
        const focused=refresh&&document.activeElement?.dataset.click;
        const choosing=refresh&&document.activeElement?.id==="batch-choice";
        page.innerHTML=seriesPage(j,record,detail?.report);
        if(detail)plotSeries(detail.report);
        if(focused==="series-pause")page.querySelector("[data-click=series-pause]")?.focus({preventScroll:true});
        if(choosing)$("#batch-choice")?.focus({preventScroll:true});
        document.title="正式实验 · "+j.title+" · Paper2Run";
      }else{
      const capabilities =
        !active(j) &&
        j.checkpoint &&
        ["analysis", "environment", "review", "build", "execution"].includes(
          j.checkpoint,
        )
          ? await api("setup")
          : null;
      if (token !== epoch) return;
      page.innerHTML = jobPage(j, capabilities);
      document.title = j.title + " · Paper2Run";
      }
    } else {
      job = null;
      if (name === "settings") {
        const info = await api("setup" + (refresh ? "" : "/check"));
        if (token !== epoch) return;
        page.innerHTML = settings(info, data.capacity, id);
        bindModel({...info.model,busy:info.last.running},route,perform);
        if (info.last.running) timer = setTimeout(() => route(true), 1200);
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
    if (token === epoch && job && (active(job) || live(job.series?.find(r=>name!=="series"||r.id===batch))))
      timer = setTimeout(
        () => route(true),
        job.series ? 1600 : job.status === "waiting" ? 2200 : 680,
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
  const show = pressed?.matches("button.primary, button[data-click=decide],button[data-click=configure],button[data-click=check-setup]");
  if (show) {
    pressed.disabled = true;
    pressed.textContent = pressed.dataset.click==="configure"||pressed.dataset.click==="check-setup"?"正在检查…":"提交中…";
  }
  document.body.setAttribute("aria-busy", "true");
  try {
    await fn();
  } catch (e) {
    if (["configure","approve-setup","check-setup"].includes(pressed?.dataset.click) && location.hash.startsWith("#/settings")) {
      modal.close()
      await route()
      const notice=document.createElement("div")
      notice.className="note warn"
      notice.setAttribute("role","alert")
      notice.textContent=e.message
      page.querySelector(".page-title")?.after(notice)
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
  if (action === "series-prepare") return perform(()=>prepareSeries(job, el.dataset.id));
  if (action === "series-start") return perform(async()=>{
    const id=el.dataset.job;
    if(job?.id!==id)throw Error("任务已更换，请重新确认。");
    const r=await api(`jobs/${id}/series/start`,{batch:el.dataset.id,ticket:el.dataset.ticket});
    modal.close();
    const hash=`#/series/${id}/${r.id}`;
    if(location.hash===hash)await route();
    else location.hash=hash;
  });
  if (action === "series-pause") return perform(async()=>{
    const id=job.id;
    await api(`jobs/${id}/series/pause`,{batch:el.dataset.id});
    if(job?.id===id)await route(true);
  });
  if (action === "restart") return perform(() => create(job.id + "/restart"));
  if (action === "default-storage") return saveDrives(null);
  if (action === "check-setup") return perform(() => route());
  if (action === "configure") return perform(() => permission(el.dataset.id));
  if (action === "approve-setup")
    return perform(async () => {
      await api("setup/confirm", {
        action: el.dataset.id,
        ticket: el.dataset.ticket,
      });
      modal.close();
      await route(true);
    });
  if (action === "resume" || action === "trial")
    return perform(async () => {
      await api("jobs/" + job.id + "/resume", { version: job.version, trial: action==="trial" });
      await route();
    });
  if (action === "package") {
    file.accept = ".exe";
    file.dataset.kind = "package";
    file.dataset.target = el.dataset.target;
    file.value = "";
    file.click();
    return;
  }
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
    file.dataset.kind = action;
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
  if (e.target.id==="batch-choice") location.hash=e.target.value;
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
  if (e.target.name === "candidate" && $("#chosen")) {
    $("#chosen").innerHTML = selected(job, e.target.value);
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
