"use strict";
// All file names and document text are inserted with textContent, never as HTML.
const token = document.querySelector('meta[name="token"]').content;
const $ = (id) => document.getElementById(id);
const PAGE = 40;
let data = null;
let shown = PAGE;
const ticked = new Set();

function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children.filter((c) => c !== null && c !== false));
  return node;
}

function size(bytes) {
  const units = ["B", "KB", "MB", "GB"];
  let i = 0;
  while (bytes >= 1024 && i < 3) { bytes /= 1024; i++; }
  return `${bytes.toFixed(i ? 1 : 0)} ${units[i]}`;
}

async function api(path, body) {
  const headers = { "X-Twinsift-Token": token };
  if (body) headers["Content-Type"] = "application/json";
  const response = await fetch(path, { method: body ? "POST" : "GET", headers, body: body && JSON.stringify(body) });
  const json = await response.json();
  if (!response.ok) throw new Error(json.error || response.statusText);
  return json;
}

const say = (text, bad = false) => { $("message").textContent = text; $("message").classList.toggle("bad", bad); };
const lines = (text) => text.split("\n").map((s) => s.trim()).filter(Boolean);
const thumb = (id, big) => `/thumb?id=${id}&token=${encodeURIComponent(token)}${big ? "&size=large" : ""}`;

// ---------------------------------------------------------------- scanning

async function poll() {
  const status = await api("/api/status");
  const bar = $("progress");
  bar.hidden = !status.running;
  if (status.running) {
    say(`${status.stage}${status.total ? `: ${status.done} of ${status.total}` : status.done ? `: ${status.done}` : ""}`);
    if (status.total) { bar.max = status.total; bar.value = status.done; } else bar.removeAttribute("value");
    setTimeout(() => poll().catch((e) => say(e.message, true)), 500);
  } else if (status.error) say(status.error, true);
  else if (status.ready) { say(""); await load(); }
}

$("scan-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    await api("/api/scan", { folders: lines($("folders").value), prefer: lines($("prefer").value) });
    ticked.clear();
    $("results").hidden = $("actionbar").hidden = true;
    await poll();
  } catch (error) { say(error.message, true); }
});

async function load() {
  data = await api("/api/results");
  const present = new Set(data.groups.flatMap((g) => g.members.map((m) => m.id)));
  for (const id of ticked) if (!present.has(id)) ticked.delete(id);
  $("results").hidden = $("actionbar").hidden = false;
  $("report-html").href = `/report?token=${encodeURIComponent(token)}`;
  $("report-json").href = `/report?format=json&token=${encodeURIComponent(token)}`;
  render();
}

// ---------------------------------------------------------------- results

function visibleGroups() {
  const kind = $("filter-kind").value, category = $("filter-category").value;
  const text = $("filter-text").value.toLowerCase();
  return data.groups.filter((g) => (!kind || g.kind === kind) && (!category || g.category === category)
    && (!text || g.members.some((m) => m.path.toLowerCase().includes(text))));
}

const CATEGORY = { exact: "Exact copies", copies: "Same content, altered", similar: "Similar: review" };

function memberCard(group, member) {
  const keeper = member.id === group.keeper;
  const box = el("input", { type: "checkbox", checked: ticked.has(member.id), id: `f${member.id}` });
  box.dataset.id = member.id;
  box.addEventListener("change", () => {
    if (box.checked && group.members.every((m) => m.id === member.id || ticked.has(m.id))) {
      box.checked = false;
      say("At least one file in every group stays. Untick another copy first.", true);
      return;
    }
    box.checked ? ticked.add(member.id) : ticked.delete(member.id);
    card.classList.toggle("ticked", box.checked);
    selection();
  });
  let preview = null;
  if (group.kind === "image") {
    preview = el("button", { className: "preview", type: "button", title: "Compare with the reference file" },
      el("img", { src: thumb(member.id), alt: member.rel, loading: "lazy" }));
    preview.addEventListener("click", () => compare(group, member));
  }
  const badges = el("div", { className: "badges" },
    keeper && el("span", { className: "badge keep", textContent: "suggested keeper" }),
    member.suggested && el("span", { className: "badge safe", textContent: "exact copy" }),
    ...member.flags.map((f) => el("span", { className: "badge intent", textContent: `likely intentional: ${f}` })));
  const facts = [size(member.size), member.width ? `${member.width} × ${member.height}` : null,
    new Date(member.modified * 1000).toISOString().slice(0, 10)].filter(Boolean).join(" · ");
  const compareButton = group.kind === "document" && !keeper &&
    el("button", { type: "button", className: "quiet small", textContent: "Text diff" });
  if (compareButton) compareButton.addEventListener("click", () => diff(group, member));
  const card = el("li", { className: `file${keeper ? " is-keeper" : ""}${ticked.has(member.id) ? " ticked" : ""}` },
    preview,
    el("label", { htmlFor: `f${member.id}` }, box, el("span", { textContent: member.rel, title: member.path })),
    el("div", { className: "relation", textContent: member.relation }),
    el("div", { className: "facts", textContent: facts }),
    badges, compareButton);
  return card;
}

function groupCard(group) {
  const intentional = el("button", { type: "button", className: "quiet small", textContent: "Mark as intentional" });
  intentional.addEventListener("click", async () => {
    try {
      await api("/api/intentional", { group: group.id });
      group.members.forEach((m) => ticked.delete(m.id));
      await load();
      say("Marked as intentional. It will not be raised again unless its files change.");
    } catch (error) { say(error.message, true); }
  });
  return el("article", { className: `group ${group.category}` },
    el("div", { className: "group-head" },
      el("h3", { textContent: CATEGORY[group.category] }),
      el("span", { textContent: `${group.members.length} files · ${size(group.reclaimable)} reclaimable` }),
      intentional),
    el("p", { className: "reason", textContent: group.reason }),
    el("ul", {}, ...group.members.map((m) => memberCard(group, m))));
}

function extras() {
  const sections = [];
  const list = (title, note, items) => items.length &&
    sections.push(el("h4", { textContent: title }), el("p", { textContent: note }),
      el("ul", {}, ...items.slice(0, 100).map((t) => el("li", { textContent: t }))));
  list("Identical folders", "Every file and sub-folder matches byte for byte.",
    data.folder_twins.map((f) => `${f.folders.join("  =  ")}  (${f.files} files, ${size(f.bytes)} each)`));
  list("Same name, different content", "A warning, not a duplicate. Twinsift never suggests removing these.",
    data.name_clashes.map((paths) => paths.join("  |  ")));
  const marked = Object.entries(data.intentional).map(([id, paths]) => {
    const forget = el("button", { type: "button", className: "quiet small", textContent: "Forget (rescan to see it)" });
    forget.addEventListener("click", async () => { await api("/api/forget", { group: id }); await load(); });
    return el("li", {}, `${paths.join("  |  ")} `, forget);
  });
  if (marked.length) sections.push(el("h4", { textContent: "Marked intentional" }), el("ul", {}, ...marked));
  list("Skipped on purpose", "", Object.entries(data.skipped).map(([why, n]) => `${why}: ${n}`));
  $("extras").querySelector("summary").textContent =
    `${data.folder_twins.length} identical folder set(s), ${data.name_clashes.length} name clash(es), skipped items`;
  $("extras").querySelector("div").replaceChildren(...sections);
}

function stat(value, label) {
  return el("div", { className: "stat" }, el("strong", { textContent: value }), el("span", { textContent: label }));
}

function render() {
  $("summary").replaceChildren(stat(size(data.reclaimable), "safely reclaimable"),
    stat(data.groups.length, "groups"), stat(data.scanned, "files scanned"), stat(data.ignored, "hidden as intentional"));
  const groups = visibleGroups();
  $("groups").replaceChildren(...groups.slice(0, shown).map(groupCard));
  if (!groups.length) $("groups").append(el("p", { textContent: "No duplicate groups match." }));
  $("more").hidden = groups.length <= shown;
  extras();
  selection();
}

function selection() {
  let bytes = 0, lookalikes = 0;
  for (const group of data.groups) for (const m of group.members) {
    if (!ticked.has(m.id)) continue;
    bytes += m.size;
    if (!group.members.some((o) => !ticked.has(o.id) && o.sha === m.sha)) lookalikes++;
  }
  $("selection").textContent = `${ticked.size} ticked · ${size(bytes)}` +
    (lookalikes ? ` · ${lookalikes} not byte-identical to anything kept` : "");
  $("apply").disabled = !ticked.size;
  return lookalikes;
}

for (const id of ["filter-kind", "filter-category", "filter-text"]) {
  $(id).addEventListener("input", () => { shown = PAGE; render(); });
}
$("more").addEventListener("click", () => { shown += PAGE; render(); });
$("tick-none").addEventListener("click", () => { ticked.clear(); render(); });
$("tick-suggested").addEventListener("click", () => {
  // only what the current filters show, so nothing gets ticked out of sight
  for (const g of visibleGroups()) for (const m of g.members) if (m.suggested) ticked.add(m.id);
  render();
});

// ---------------------------------------------------------------- dialogs

function open(title, ...content) {
  $("dialog-title").textContent = title;
  $("dialog-body").replaceChildren(...content.filter(Boolean));
  if (!$("dialog").open) $("dialog").showModal();
}
$("dialog-close").addEventListener("click", () => $("dialog").close());

function confirmDialog(title, text, action, needsBox) {
  const box = needsBox && el("input", { type: "checkbox" });
  const go = el("button", { type: "button", textContent: "Confirm", disabled: Boolean(needsBox) });
  if (box) box.addEventListener("change", () => { go.disabled = !box.checked; });
  go.addEventListener("click", () => { $("dialog").close(); action(); });
  open(title, el("p", { textContent: text }), box && el("label", { className: "warn" }, box, ` ${needsBox}`), go);
}

$("apply").addEventListener("click", () => {
  const lookalikes = selection();
  confirmDialog(`Move ${ticked.size} file(s) to quarantine?`,
    "They are moved into a _Twinsift_Quarantine folder inside the scanned folder, not deleted. " +
    "Each file is re-checked first, and you can undo the whole batch.",
    async () => {
      try {
        const journal = await api("/api/quarantine", { ids: [...ticked], include_similar: lookalikes > 0 });
        ticked.clear();
        await load();
        const moved = journal.entries.filter((e) => e.status === "moved").length;
        say(`Moved ${moved} file(s).` + (journal.skipped.length
          ? ` Skipped ${journal.skipped.length}: ${journal.skipped[0].reason}.` : " Undo is under Quarantine and undo."),
          journal.skipped.length > 0);
      } catch (error) { say(error.message, true); }
    },
    lookalikes ? `I looked at the ${lookalikes} file(s) that differ from what I am keeping.` : null);
});

function compare(group, member) {
  const reference = group.members.find((m) => m.id === group.keeper);
  const figure = (m, caption) => el("figure", {},
    el("img", { src: thumb(m.id, true), alt: m.rel }),
    el("figcaption", { textContent: `${caption}: ${m.rel} · ${m.width} × ${m.height} · ${size(m.size)}` }));
  open(member.relation, el("div", { className: "side-by-side" },
    figure(reference, "Keeper"), figure(member, "This file")));
}

async function diff(group, member) {
  const reference = group.members.find((m) => m.id === group.keeper);
  try {
    const { rows } = await api(`/api/diff?a=${reference.id}&b=${member.id}`);
    const table = el("table", { className: "diff" },
      el("thead", {}, el("tr", {}, el("th", { textContent: reference.rel }), el("th", { textContent: member.rel }))),
      el("tbody", {}, ...rows.map(([tag, left, right]) =>
        el("tr", { className: tag }, el("td", { textContent: left }), el("td", { textContent: right })))));
    open(member.relation, table);
  } catch (error) { say(error.message, true); }
}

$("history-button").addEventListener("click", history);

async function history() {
  const { batches } = await api("/api/batches");
  const items = batches.map((batch) => {
    const count = (s) => batch.entries.filter((e) => e.status === s).length;
    const act = async (path) => {
      try {
        const report = await api(path, { batch: batch.id });
        const done = (report.restored || report.recycled).length + (report.renamed || []).length;
        const problems = report.problems.map((p) => `${p.path}: ${p.reason}`).join("; ");
        say(`${done} restored or moved.` + (report.renamed && report.renamed.length
          ? ` ${report.renamed.length} got a "(restored)" name because the original path is taken.` : "") +
          (problems && ` Problems: ${problems}`), Boolean(problems));
        await history();
      } catch (error) { say(error.message, true); }
    };
    const undoButton = el("button", { type: "button", textContent: "Undo", disabled: !count("moved") && !count("pending") });
    undoButton.addEventListener("click", () => act("/api/undo"));
    const binButton = el("button", { type: "button", className: "quiet", textContent: "Send to Recycle Bin", disabled: !count("moved") });
    binButton.addEventListener("click", () => confirmDialog("Send this batch to the Recycle Bin?",
      "To undo afterwards, first restore the batch folder from the Windows Recycle Bin, then press Undo here.",
      () => act("/api/recycle")));
    return el("li", {},
      el("strong", { textContent: batch.created }),
      el("span", { textContent: ` ${count("moved")} in quarantine, ${count("restored")} restored` }),
      el("details", {}, el("summary", { textContent: "Files" }),
        el("ul", {}, ...batch.entries.map((e) => el("li", { textContent: `${e.status}: ${e.original}` })))),
      undoButton, binButton);
  });
  open("Quarantine and undo", items.length ? el("ul", { className: "batches" }, ...items)
    : el("p", { textContent: "Nothing has been quarantined yet." }),
    el("p", { textContent: "Run a new scan after undoing to see the files again." }));
}

poll().catch((error) => say(error.message, true));
