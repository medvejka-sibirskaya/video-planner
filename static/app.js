"use strict";
const $ = (id) => document.getElementById(id);
let source, brief, selectedChoice, plan, runId;
let busy = false;

function el(tag, value) {
  const node = document.createElement(tag);
  node.textContent = value;
  return node;
}

async function api(route, input) {
  const response = await fetch("/api/" + route, {
    method: "POST",
    headers: {"Content-Type": "application/json", "X-Run-ID": runId || ""},
    body: JSON.stringify(input)
  });
  const result = await response.json().catch(() => null);
  if (!response.ok || !result) {
    throw new Error(result ? result.step + ": " + result.error : "Сервис не ответил.");
  }
  return result;
}

async function action(label, operation) {
  if (busy) return;
  busy = true;
  $("error").hidden = true;
  $("status").textContent = label;
  document.querySelectorAll("button").forEach((b) => b.disabled = true);
  try {
    await operation();
    $("status").textContent = "Готово.";
  } catch (error) {
    $("error").textContent = error.message || "Не удалось выполнить действие.";
    $("error").hidden = false;
    $("status").textContent = "";
  } finally {
    busy = false;
    document.querySelectorAll("button").forEach((b) => b.disabled = false);
  }
}

function downloadMarkdown(text, name) {
  const file = URL.createObjectURL(new Blob([text], {type: "text/markdown;charset=utf-8"}));
  const link = document.createElement("a");
  link.href = file;
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(file), 1000);
}

function ideaText(idea, article, recommended) {
  const literal = (value) => String(value).trim().replace(/\s+/gu, " ")
    .replace(/[&<>]/gu, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;"})[c])
    .replace(/[\\!\[\]*_#`~|]/gu, "\\function renderBrief() {");
  const lines = [
    "# " + literal(idea.title), "",
    "Источник: " + literal(article.title) + " (" + literal(article.url) + ")", "",
    ...(recommended ? ["Рекомендуемый замысел", ""] : []),
    "**Для кого:** " + literal(idea.audience), "",
    "**Зачем:** " + literal(idea.goal), "",
    "**Первый кадр:** " + literal(idea.opening), "",
  ];
  if (idea.techniques.length) lines.push("## Методы и инструменты", "", ...idea.techniques.map(
    (t) => "- " + literal(t.method) + " / " + literal(t.tool) + ": " + literal(t.reason)
  ), "");
  if (idea.materials.length) lines.push("## Что подготовить", "",
    ...idea.materials.map((m) => "- " + literal(m)), "");
  return lines.join("\n");
}

function renderBrief() {
  $("ideas").hidden = false;
  $("source-title").textContent = "Источник: " + source.title;
  $("options").replaceChildren();
  brief.concepts.forEach((idea, i) => {
    const card = el("article", "");
    card.className = "concept concept-" + (i + 1);
    const label = el("label", "");
    const check = document.createElement("input");
    check.type = "checkbox"; check.value = i;
    label.append(check, el("span", idea.title));
    const badge = el("span", i === brief.recommended ? "Рекомендую" : "Замысел " + (i + 1));
    badge.className = i === brief.recommended ? "tag tag-recommended" : "tag";
    card.append(badge);
    card.append(label, el("p", "Для кого: " + idea.audience + ". Зачем: " + idea.goal),
      el("p", "Первый кадр: " + idea.opening));
    const list = el("ul", "");
    for (const t of idea.techniques) list.append(el("li", t.method + " / " + t.tool + ": " + t.reason));
    card.append(list);
    if (idea.materials.length) card.append(el("p", "Подготовить: " + idea.materials.join("; ")));
    const save = el("button", "Сохранить замысел");
    save.type = "button";
    save.className = "secondary save-idea";
    save.setAttribute("aria-label", "Сохранить замысел: " + idea.title);
    const article = source;
    const recommended = i === brief.recommended;
    save.addEventListener("click", () => {
      const slug = idea.title.toLowerCase().replace(/[^\p{L}\p{N}]+/gu, "-")
        .replace(/^-+|-+$/gu, "").slice(0, 60).replace(/-+$/u, "");
      const index = String(i + 1).padStart(2, "0");
      downloadMarkdown(ideaText(idea, article, recommended),
        "замысел-" + index + (slug ? "-" + slug : "") + ".md");
    });
    card.append(save);
    $("options").append(card);
  });
  $("questions").replaceChildren(...brief.questions.map((q) => el("p", q)));
  $("clarify").hidden = !brief.questions.length;
  $("assumptions").textContent = brief.rationale + (brief.assumptions.length
    ? " Допущения: " + brief.assumptions.join("; ") : "");
}

$("source-form").addEventListener("submit", (event) => {
  event.preventDefault();
  action("Читаю страницу и подбираю замыслы…", async () => {
    const priorRun = runId;
    runId = "";
    let r;
    try { r = await api("start", {url: $("url").value.trim()}); }
    catch (error) { runId = priorRun; throw error; }
    ({source, brief, run_id: runId} = r);
    $("plan").hidden = true;
    $("answers").value = "";
    $("direction").value = "";
    renderBrief();
  });
});

$("clarify").addEventListener("submit", (event) => {
  event.preventDefault();
  action("Учитываю уточнения…", async () => {
    brief = await api("refine", {source, answers: $("answers").value.trim()});
    $("plan").hidden = true;
    renderBrief();
  });
});

function generate(auto) {
  action("Составляю съёмочный план…", async () => {
    const selected = auto ? [] : Array.from(
      $("options").querySelectorAll(":checked"), (box) => Number(box.value)
    );
    if (!auto && (selected.length < 1 || selected.length > 2)) {
      throw new Error("Выбери один или два замысла, либо нажми «Выбери за меня».");
    }
    const choice = {source, brief, selected, direction: $("direction").value.trim()};
    const result = await api("plan", choice);
    selectedChoice = choice;
    plan = result;
    renderPlan();
  });
}

function renderPlan() {
  $("plan").hidden = false;
  $("blocks").replaceChildren();
  $("timeline").replaceChildren();
  const names = {intro: "Вступление", body: "Основной блок", outro: "Финал"};
  plan.blocks.forEach((b, index) => {
    const card = el("article", "");
    card.id = "scene-" + (index + 1);
    card.className = "scene scene-" + (names[b.kind] ? b.kind : "body");
    const clip = el("a", "");
    clip.href = "#" + card.id;
    clip.className = "clip " + card.className.split(" ")[1];
    const label = el("span", String(index + 1).padStart(2, "0") + " · " + (names[b.kind] || "Блок"));
    clip.append(label, el("strong", b.title));
    $("timeline").append(clip);
    card.append(el("h3", (index + 1) + ". " + b.title), el("p", b.description),
      el("p", "Сказать: " + b.say), el("p", "Показать: " + b.show),
      el("p", "Титр: " + b.caption), el("p", "Методы: " + b.techniques.join("; ")));
    const detail = document.createElement("details");
    const text = document.createElement("textarea");
    text.placeholder = "Что исправить в этом блоке?";
    text.setAttribute("aria-label", "Пожелание к блоку " + (index + 1));
    text.maxLength = 800;
    const revise = el("button", "Переделать только этот блок");
    revise.type = "button";
    revise.addEventListener("click", () => action("Переделываю один блок…", async () => {
      if (!text.value.trim()) throw new Error("Напиши, что изменить.");
      plan = await api("revise", {
        choice: selectedChoice, plan, index, feedback: text.value.trim()
      });
      renderPlan();
    }));
    detail.append(el("summary", "Поправить блок"), text, revise);
    card.append(detail);
    $("blocks").append(card);
  });
}

function planText() {
  return ["# План видео", "", ...plan.blocks.flatMap((b) => [
    "## " + b.title, b.description, "Сказать: " + b.say, "Показать: " + b.show,
    "Титр: " + b.caption, "Методы: " + b.techniques.join("; "), ""
  ])].join("\n");
}

$("generate").addEventListener("click", () => generate(false));
$("auto").addEventListener("click", () => generate(true));
$("copy").addEventListener("click", () => action("Копирую…", async () => {
  await navigator.clipboard.writeText(planText());
}));
$("download").addEventListener("click", () => {
  downloadMarkdown(planText(), "video-plan.md");
});
