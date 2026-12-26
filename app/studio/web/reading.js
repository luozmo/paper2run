import { esc, icon, external } from "./ui.js";

export function repositories(j, btn) {
  const items = new Map(j.candidates.map((o) => [o.url, o]));
  const order = (j.display_order || [...items.keys()]).filter((u) =>
    items.has(u),
  );
  function line(url, i) {
    const item = items.get(url);
    const meta = j.candidate_links?.[url];
    const role =
      meta?.role ||
      (item.evidence?.some((e) => e.kind === "paper")
        ? "论文提及，待核对"
        : "来源待核对");
    const origin = [meta?.page ? `第 ${meta.page} 页` : "", meta?.origin]
      .filter(Boolean)
      .join(" · ");
    return `<div class="repo-row"><label class="option">
    <input name="candidate" type="radio" value="${esc(url)}" ${i === 0 ? "checked" : ""}>
    <span class="repo">
    <strong>${esc(url.replace("https://github.com/", ""))}</strong>
    <small><b>${esc(role)}</b> ${origin ? " · " + esc(origin) : ""}</small>
    ${meta?.quote ? `<span class="quote">${esc(meta.quote)}</span>` : ""}
    <small>${j.cached?.[url] ? "已缓存 · " + esc(j.cached[url].slice(0, 8)) : "从 GitHub 获取代码"}</small></span>
    ${external(url, "查看")}</label>
    ${i === 0 ? `<div id="repo-confirm" class="actions">${btn("choose")}<span class="muted">只检查代码，不执行</span></div>` : ""}</div>`;
  }
  return `<div class="spread"><h2>选择代码仓库</h2><button class="link" data-click="rename">${icon("pencil")}校正标题</button></div>
  ${j.repo_warning ? `<div class="note warn">${esc(j.repo_warning)}</div>` : ""}
  ${order.length ? `<div class="choices">${line(order[0], 0)}</div>` : `<p class="sub">没有找到代码仓库。可手动指定或联网检索。</p>`}
  ${
    order.length > 1
      ? `<details class="other-repos"><summary>其他候选 · ${order.length - 1} 个 ${icon("chevron-down")}</summary>
    <div class="choices">${order
      .slice(1)
      .map((url, i) => line(url, i + 1))
      .join("")}</div></details>`
      : ""
  }
  <div class="row repo-tools">
  <button data-click="manual" class="secondary">${icon("plus")}指定仓库</button>
  ${j.prompt.actions.includes("search") ? btn("search", "联网搜索 GitHub", "secondary", "search") : ""}
  ${btn("finish", "仅生成分析报告", "secondary", "file-text")}</div>
  ${j.excerpt ? `<details><summary>论文文本摘录${icon("chevron-down")}</summary><pre>${esc(j.excerpt)}</pre></details>` : ""}`;
}

export function bindRepos() {
  const action = document.querySelector("#repo-confirm");
  if (!action) return;
  const hint = action.querySelector(".muted");
  const more = document.querySelector(".other-repos");
  function sync() {
    const radio = document.querySelector(".repo-row input:checked");
    if (!radio) return;
    if (more && !more.open && more.contains(radio)) {
      more.before(action);
      hint.textContent =
        "已选择 " + radio.value.replace("https://github.com/", "");
    } else {
      radio.closest(".repo-row").append(action);
      hint.textContent = "只检查代码，不执行";
    }
  }
  for (const radio of document.querySelectorAll(".repo-row input")) {
    radio.addEventListener("change", sync);
  }
  more?.addEventListener("toggle", sync);
}

export function localReport(j) {
  const source =
    j.source === "import"
      ? "导入记录"
      : j.source === "pdf" && !j.plan
        ? "本地基础分析"
        : "本地分析";
  const repo = j.repository;
  const facts = [j.plan?.experiment_name, j.plan?.dataset]
    .filter(Boolean)
    .join(" · ");
  const buttons = [
    ["word", "Word"],
    ["markdown", "Markdown"],
  ]
    .filter(([k]) => j.files.includes(k))
    .map(
      ([k, label]) =>
        `<a class="link" href="/api/jobs/${j.id}/files/${k}" download>${icon("download")}${label}</a>`,
    )
    .join("");
  const version = j.checkout?.revision || j.commit;
  return `<div class="reader">
    <div class="spread"><h2>${source}报告</h2><div class="row report-links">${buttons}</div></div>
    ${facts ? `<p class="chosen-summary"><b>已选实验</b>　${esc(facts)}</p>` : ""}
    ${
      repo
        ? `<p class="source-label">代码来源　${external(repo, repo.replace("https://github.com/", ""))}
    ${version ? `<span title="${esc(version)}">${j.checkout?.kind === "git" ? "本地检出" : "归档版本"} ${esc(version.slice(0, 12))}</span>` : ""}</p>`
        : ""
    }
    ${j.files.includes("markdown") ? `<article id="report-reader" aria-label="本地分析报告正文"><p class="sub">正在读取本地报告…</p></article>` : "<p>没有可预览的 Markdown 报告。</p>"}
 </div>`;
}

function literalTable(table) {
  const wrapper = document.createElement("div");
  wrapper.className = "reader-table";
  wrapper.setAttribute("tabindex", "0");
  table.replaceWith(wrapper);
  wrapper.append(table);
}
export async function bindReport(j) {
  const view = document.querySelector("#report-reader");
  if (!view) return;
  try {
    const reply = await fetch(`/api/jobs/${j.id}/files/markdown`);
    if (!reply.ok) throw Error();
    const body = await reply.text();
    if (!view.isConnected) return;
    if (body.length > 2500000) throw Error();
    const md = window
      .markdownit({ html: false, linkify: false, breaks: true })
      .disable(["image", "link", "autolink"]);
    const root = document.createElement("div");
    root.innerHTML = md.render(body);
    view.replaceChildren();
    let section = view;
    for (const node of [...root.children]) {
      if (node.tagName === "H1") continue;
      if (node.tagName === "H2") {
        const title = node.textContent;
        if (title === "概览") {
          section = document.createElement("div");
          section.className = "report-overview";
        } else {
          section = document.createElement("details");
          section.innerHTML = `<summary>${esc(title)}${icon("chevron-down")}</summary>`;
        }
        view.append(section);
        continue;
      }
      if (
        node.tagName === "P" &&
        /^(?:作者|年份|链接|出版信息|DOI|摘要|论文信息证据)：(?:本次未提取|未提供|未提供证据)$/.test(
          node.textContent.trim(),
        )
      )
        continue;
      section.append(node);
      if (node.tagName === "TABLE") literalTable(node);
    }
    if (!view.childElementCount) throw Error();
  } catch {
    view.textContent = "本地报告暂时无法预览。可下载 Word 或 Markdown 原件。";
  }
}
