"use strict";

const $ = (id) => document.getElementById(id);
const clip = $("clip");
const source = $("source");
const importDialog = $("import-dialog");
const teacherDialog = $("teacher-dialog");
const offlineData = $("offline-lessons");
const offlineLessons = offlineData ? JSON.parse(offlineData.textContent) : null;
const state = { lesson: null, question: null, group: null, seek: false, previewEnd: null };
const teacher = { lesson: null, group: null };
const LOCAL = { "X-Listening-Classroom": "1" };
const labels = { audio: "听力音频", paper: "原试卷", guide: "答案解析" };

async function api(path, options) {
  const response = await fetch(path, { cache: "no-store", redirect: "error", ...options });
  if (response.headers.get("X-Listening-Classroom") !== "1") {
    throw new Error("请求未到达本机课堂。请双击 Start.bat，从启动窗口打开显示的 127.0.0.1 地址。");
  }
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "请求未完成。");
  return data;
}

function post(path, content) {
  return api(path, {
    method: "POST", headers: { ...LOCAL, "Content-Type": "application/json" },
    body: JSON.stringify(content),
  });
}

function status(element, text = "", error = false) {
  element.textContent = text;
  element.hidden = !text;
  element.classList.toggle("error", error);
}

function clock(seconds) {
  seconds = Math.floor(Math.max(0, seconds || 0));
  const pair = (part) => String(part).padStart(2, "0");
  return pair(Math.floor(seconds / 60)) + ":" + pair(seconds % 60);
}

function make(tag, className, text) {
  const el = document.createElement(tag);
  el.className = className;
  el.textContent = text;
  return el;
}

function needsReview(group) {
  return group.method === "review" || group.method === "manual";
}

function questionNumbers() {
  return Object.keys(state.lesson.questions).map(Number).sort((a, b) => a - b);
}

function drawNavigation() {
  const { lesson } = state;
  const rows = lesson.groups.map((group) => {
    const row = make("div", "group-list", "");
    row.dataset.group = group.id;
    const label = make("span", "group-caption", `第 ${group.id} 段`);
    const buttons = make("div", "number-buttons", "");
    for (const number of group.nums) {
      const button = make("button", "question-number", number);
      button.type = "button";
      button.dataset.num = number;
      button.setAttribute("aria-label", `第 ${number} 题`);
      buttons.append(button);
    }
    row.append(label, buttons);
    return row;
  });
  $("nav-groups").replaceChildren(...rows);
  $("nav-count").textContent = `${questionNumbers().length} 题`;
}

function showPanel(name, shown) {
  const button = $(name + "-toggle");
  $(name + "-panel").hidden = !shown;
  button.setAttribute("aria-expanded", String(shown));
  button.textContent = (shown ? "隐藏" : "显示") + (name === "answer" ? "答案与解析" : $("text-title").textContent);
  if (name === "answer") {
    const item = state.lesson.questions[state.question];
    for (const option of $("question-options").children) {
      option.classList.toggle("correct", shown && option.dataset.key === item.answer);
    }
  }
}

function drawTranscript(group, questionNumber) {
  const transcript = $("transcript");
  if (!group.transcript) {
    transcript.textContent = "答案解析中未找到此段原文，也没有可用的识别文字。";
    return;
  }

  // Preserve Python's Unicode character offsets when the transcript has supplementary characters.
  const characters = Array.from(group.transcript);
  const output = document.createDocumentFragment();
  let cursor = 0;
  for (const { start, end, questions: markedQuestions } of group.evidence || []) {
    const questions = markedQuestions.filter((number) => group.nums.includes(number));
    if (!questions.length) continue;
    if (start < cursor || end <= start || end > characters.length) continue;
    output.append(characters.slice(cursor, start).join(""));
    const current = questions.includes(questionNumber);
    const excerpt = make("mark", "transcript-evidence", "");
    excerpt.classList.toggle("current", current);
    excerpt.append(make("strong", "", characters.slice(start, end).join("")));
    const label = make("span", "evidence-questions", `第 ${questions.join("、")} 题`);
    label.lang = "zh-CN";
    label.classList.toggle("current", current);
    output.append(excerpt, label);
    cursor = end;
  }
  output.append(characters.slice(cursor).join(""));
  transcript.replaceChildren(output);
}

function selectQuestion(number, focus = false) {
  const { lesson } = state;
  const item = lesson.questions[number];
  if (!item) return;
  state.question = Number(number);
  state.group = lesson.groups.find((group) => group.id === item.group);
  const group = state.group;
  $("question-label").textContent = `第 ${number} 题`;
  $("group-label").textContent = group.nums.length === 1
    ? `第 ${group.id} 段录音` : `第 ${group.id} 段录音 · ${group.nums.join("、")} 题共用`;
  $("question-prompt").textContent = item.prompt || `第 ${number} 题`;
  $("question-prompt").title = item.prompt_source === "audio" ? "根据录音识别的题干" : "";
  const options = item.options.map((text) => {
    const li = make("li", "option", "");
    li.dataset.key = text[0];
    li.append(make("span", "", text[0]), make("span", "", text.slice(2).trim()));
    return li;
  });
  $("question-options").replaceChildren(...options);
  $("answer").textContent = item.answer ? `参考答案　${item.answer}` : "答案文件中未匹配到本题答案。";
  $("explanation").textContent = item.explanation || "";
  $("explanation").hidden = !item.explanation;
  drawTranscript(group, state.question);
  $("text-title").textContent = group.official || !group.transcript ? "听力原文" : "语音识别文字";
  showPanel("answer", false);
  showPanel("text", false);
  for (const btn of $("nav-groups").querySelectorAll("button")) {
    btn.setAttribute("aria-current", String(Number(btn.dataset.num) === state.question));
  }
  for (const row of $("nav-groups").children) {
    row.classList.toggle("active", Number(row.dataset.group) === group.id);
  }
  const numbers = questionNumbers();
  const index = numbers.indexOf(state.question);
  $("prev").disabled = index === 0;
  $("next").disabled = index === numbers.length - 1;
  loadClip();
  if (focus) $("question-prompt").focus({ preventScroll: true });
}

function mediaUrl(name) {
  const folder = offlineLessons ? "lessons" : "/media";
  return `${folder}/${state.lesson.id}/${name}.mp3`;
}

function loadClip() {
  const { group } = state;
  clip.pause();
  state.seek = false;
  const available = group.start !== null;
  if (available) {
    clip.src = mediaUrl(`clip-${group.id}`) + (offlineLessons ? "" : `?v=${Date.now()}`);
    clip.playbackRate = Number($("speed").value);
  } else {
    clip.removeAttribute("src");
    clip.load();
  }
  for (const id of ["play", "replay", "seek", "speed"]) $(id).disabled = !available;
  $("clip-summary").textContent = available
    ? `${clock(group.start)} – ${clock(group.end)}` : "这道题暂无可播放片段。";
  $("seek").value = 0;
  $("elapsed").textContent = "00:00";
  $("duration").textContent = clock(available ? group.end - group.start : 0);
  status($("player-error"));
  setPlayLabel();
}

function setPlayLabel() {
  const playing = !clip.paused && !clip.ended;
  $("play").classList.toggle("playing", playing);
  $("play-label").textContent = playing ? "暂停" : "播放";
  $("play").setAttribute("aria-label", $("play-label").textContent);
  $("play").title = $("play-label").textContent;
}

async function play(reset = false) {
  if (state.group?.start == null) return;
  try {
    if (reset || clip.ended) clip.currentTime = 0;
    await clip.play();
    status($("player-error"));
  } catch (error) {
    if (error.name !== "AbortError") status($("player-error"), "片段暂时无法播放，请重新选择小题。", true);
  }
}

function updateTime() {
  const duration = Number.isFinite(clip.duration) ? clip.duration : 0;
  if (!duration) return;
  $("seek").max = duration;
  $("duration").textContent = clock(duration);
  if (!state.seek) {
    $("seek").value = clip.currentTime;
    $("elapsed").textContent = clock(clip.currentTime);
  }
}

async function openLesson(id, position) {
  const lesson = offlineLessons ? offlineLessons.find((item) => item.id === id) : await api(`/api/lessons/${id}`);
  clip.pause();
  state.lesson = lesson;
  $("workspace").hidden = false;
  $("empty").hidden = true;
  $("lesson-select").value = id;
  $("lesson-name").textContent = lesson.title;
  $("lesson-stats").textContent = `${Object.keys(lesson.questions).length} 道小题 · ${lesson.groups.length} 段录音 · 原录音 ${clock(lesson.duration)}`;
  for (const part of ["paper", "guide"]) {
    const link = $(part + "-link");
    link.href = offlineLessons ? `lessons/${id}/${lesson.docs[part].file}` : `/documents/${id}/${part}`;
    link.title = lesson.docs[part].name;
  }
  drawNavigation();
  selectQuestion(lesson.questions[position] ? position : questionNumbers()[0]);
}

async function loadLibrary() {
  const list = offlineLessons || await api("/api/lessons");
  $("lesson-select").replaceChildren(...list.map((item) => {
    const option = make("option", "", item.title);
    option.value = item.id;
    return option;
  }));
  $("lesson-select").parentElement.hidden = list.length < 2;
  if (!list.length) {
    $("workspace").hidden = true;
    $("empty").hidden = Boolean(offlineLessons);
    return;
  }
  await openLesson(list[0].id);
}

function importProgress(text, error = false) {
  status($("import-status"), text, error);
}

function busy(dialog, disabled) {
  dialog.dataset.busy = String(disabled);
  for (const element of dialog.querySelectorAll("input, select, button")) element.disabled = disabled;
}

async function importLesson(event) {
  event.preventDefault();
  const values = new FormData(event.currentTarget);
  const title = $("title-field").value;
  const id = crypto.randomUUID().replaceAll("-", "");
  let review = false;
  $("import-review-link").hidden = true;
  busy(importDialog, true);
  try {
    const inputs = {};
    for (const [part, label] of Object.entries(labels)) {
      const file = values.get(part);
      importProgress(`正在上传${label}…`);
      inputs[part] = await api(`/api/upload/${id}/${part}`, {
        method: "PUT", headers: { ...LOCAL, "X-File-Name": encodeURIComponent(file.name) }, body: file,
      });
    }
    await post(`/api/jobs/${id}`, { title, inputs });
    for (;;) {
      const job = await api(`/api/jobs/${id}`);
      if (job.state === "error") throw new Error(job.detail);
      if (job.state === "ready" || job.state === "review") {
        review = job.state === "review";
        break;
      }
      importProgress(job.detail);
      await new Promise((resolve) => setTimeout(resolve, 900));
    }
    if (!review) await loadLibrary();
    $("import-form").reset();
    if (review) {
      importProgress("新课件已保存为草稿，请前往教师后台校对。");
      $("import-review-link").hidden = false;
    } else {
      importProgress();
      importDialog.close();
    }
  } catch (error) {
    importProgress(error.message, true);
  } finally {
    busy(importDialog, false);
  }
}

function option(label, value) {
  const item = make("option", "", label);
  item.value = value;
  return item;
}

function groupName(group) {
  return `第 ${group.nums.join("、")} 题${needsReview(group) ? "（待校对）" : ""}`;
}

function teacherActions() {
  if (!teacher.lesson) return;
  const remaining = teacher.lesson.groups.filter(needsReview).length;
  $("teacher-summary").textContent = remaining ? `${remaining} 段需要试听确认` : "所有片段均已就绪";
  $("teacher-publish").hidden = !teacher.lesson.draft;
  $("teacher-publish").disabled = remaining !== 0;
}

function drawTeacher(groupId) {
  const { lesson } = teacher;
  const groups = [...lesson.groups].sort((a, b) => Number(needsReview(b)) - Number(needsReview(a)) || a.nums[0] - b.nums[0]);
  $("teacher-group").replaceChildren(...groups.map((group) => option(groupName(group), group.id)));
  $("teacher-group").value = groups.some((group) => group.id === groupId) ? groupId : groups[0].id;
  status($("teacher-warning"), lesson.warnings.join(" "));
  for (const part of ["paper", "guide"]) $("teacher-" + part).href = `/documents/${lesson.id}/${part}`;
  teacherActions();
  drawTeacherGroup();
}

function drawTeacherGroup() {
  teacher.group = teacher.lesson.groups.find((item) => item.id === Number($("teacher-group").value));
  const { group, lesson } = teacher;
  const candidates = $("listen-candidates");
  candidates.replaceChildren();
  candidates.hidden = !needsReview(group) || !group.listen_candidates?.length;
  for (const time of group.listen_candidates || []) {
    const button = make("button", "button subtle", "试听 " + clock(time));
    button.type = "button";
    button.onclick = async () => {
      source.currentTime = time;
      state.previewEnd = time + 24;
      try { await source.play(); }
      catch (error) { status($("teacher-status"), error.message, true); }
    };
    candidates.append(button);
  }
  source.pause();
  state.previewEnd = null;
  status($("trim-subtitle"), group.review_reason || (needsReview(group) ? "请试听确认这段录音对应所选小题。" : ""));
  if (needsReview(group)) {
    for (const number of group.nums) {
      const target = lesson.groups.find((item) => item.id === lesson.questions[number].suggested_group);
      if (target && target !== group) {
        $("trim-subtitle").append(` 第 ${number} 题也可对照第 ${target.nums.join("、")} 题所在录音。`);
      }
    }
  }
  $("teacher-questions").textContent = group.nums.map((n) => `${n}. ${lesson.questions[n].prompt || "原试卷仅提供选项"}`).join("\n");
  $("teacher-transcript").textContent = group.transcript || "暂无可对照的原文。";
  $("regroup-question").replaceChildren(...group.nums.map((n) => option(`第 ${n} 题`, n)));
  const targets = lesson.groups.filter((item) => item.id !== group.id).map((item) => option(groupName(item), item.id));
  if (group.nums.length > 1) targets.push(option("单独设置一段录音", "new"));
  $("regroup-target").replaceChildren(option("选择录音片段", ""), ...targets);
  $("trim-a").max = $("trim-b").max = Math.ceil(lesson.duration * 100) / 100;
  $("trim-a").value = group.start ?? "";
  $("trim-b").value = group.end ?? "";
  const url = `/media/${lesson.id}/source.mp3`;
  if (source.getAttribute("src") !== url) source.src = url;
  if (source.readyState >= 1) source.currentTime = group.start ?? 0;
}

async function loadTeacher(id) {
  teacher.lesson = await api(`/api/lessons/${id}`);
  $("teacher-workspace").hidden = false;
  drawTeacher();
}

async function openTeacher() {
  clip.pause();
  teacher.lesson = teacher.group = null;
  $("teacher-workspace").hidden = $("teacher-publish").hidden = true;
  $("teacher-summary").textContent = "";
  status($("teacher-status"));
  teacherDialog.showModal();
  try {
    const { draft, current } = await api("/api/teacher");
    $("teacher-lesson").replaceChildren(...[draft && option("待校对的草稿", draft), current && option("当前课堂课件", current)].filter(Boolean));
    if (draft || current) await loadTeacher(draft || current);
    else status($("teacher-status"), "导入课件后，可以在这里校对录音。");
  } catch (error) {
    status($("teacher-status"), error.message, true);
  }
}

function trimValues() {
  const start = $("trim-a").valueAsNumber;
  const end = $("trim-b").valueAsNumber;
  if (!Number.isFinite(start) || !Number.isFinite(end) || start < 0 || end - start < 0.49 ||
      end > teacher.lesson.duration + 0.005) {
    throw new Error("填写有效的起止秒数，片段至少 0.5 秒。");
  }
  return { start, end };
}

async function previewTrim() {
  try {
    const { start, end } = trimValues();
    source.currentTime = start;
    state.previewEnd = end;
    await source.play();
    status($("teacher-status"));
  } catch (error) {
    status($("teacher-status"), error.message, true);
  }
}

async function teacherWrite(action) {
  try {
    busy(teacherDialog, true);
    source.pause();
    status($("teacher-status"));
    await action();
  } catch (error) {
    status($("teacher-status"), error.message, true);
  } finally {
    busy(teacherDialog, false);
    teacherActions();
  }
}

async function saveTeacherGroup() {
  const { lesson, group } = teacher;
  teacher.lesson = await post(`/api/lessons/${lesson.id}/trim/${group.id}`, trimValues());
  drawTeacher(lesson.draft ? undefined : group.id);
  if (!lesson.draft && state.lesson?.id === lesson.id) await openLesson(lesson.id, state.question);
}

function changedTimes() {
  const { group } = teacher;
  return group && ["a", "b"].some((name, i) => $("trim-" + name).value !== String((i === 0 ? group.start : group.end) ?? ""));
}

function moveQuestion(offset) {
  const numbers = questionNumbers();
  const next = numbers[numbers.indexOf(state.question) + offset];
  if (next) selectQuestion(next, true);
}

$("nav-groups").addEventListener("click", (event) => {
  const button = event.target.closest("button[data-num]");
  if (button) selectQuestion(button.dataset.num);
});
$("prev").addEventListener("click", () => moveQuestion(-1));
$("next").addEventListener("click", () => moveQuestion(1));
$("answer-toggle").addEventListener("click", () => showPanel("answer", $("answer-panel").hidden));
$("text-toggle").addEventListener("click", () => showPanel("text", $("text-panel").hidden));
$("play").addEventListener("click", () => clip.paused || clip.ended ? play() : clip.pause());
$("replay").addEventListener("click", () => play(true));
$("speed").addEventListener("change", () => { clip.playbackRate = Number($("speed").value); });
for (const name of ["play", "pause", "ended"]) clip.addEventListener(name, setPlayLabel);
for (const name of ["loadedmetadata", "durationchange", "timeupdate"]) clip.addEventListener(name, updateTime);
clip.addEventListener("error", () => {
  if (state.group?.start != null) status($("player-error"), "加载音频失败，请重新选择小题。", true);
});
$("seek").addEventListener("input", (event) => {
  if (!Number.isFinite(clip.duration)) return;
  state.seek = true;
  clip.currentTime = Number(event.target.value);
  $("elapsed").textContent = clock(clip.currentTime);
});
$("seek").addEventListener("change", () => { state.seek = false; updateTime(); });
$("seek").addEventListener("blur", () => { state.seek = false; updateTime(); });
$("lesson-select").addEventListener("change", async (event) => {
  const picker = event.currentTarget;
  picker.disabled = true;
  try {
    await openLesson(picker.value);
    $("system-status").textContent = "";
  } catch (error) {
    $("system-status").textContent = error.message;
    picker.value = state.lesson.id;
  } finally {
    picker.disabled = false;
  }
});
for (const id of ["import-open", "empty-import"]) {
  $(id).addEventListener("click", () => { clip.pause(); importDialog.showModal(); });
}
for (const dialog of [importDialog, teacherDialog]) {
  dialog.querySelector(".close-dialog").addEventListener("click", () => dialog.close());
  dialog.addEventListener("cancel", (event) => {
    if (dialog.dataset.busy === "true") event.preventDefault();
  });
}
$("import-form").addEventListener("submit", importLesson);
$("import-review-link").addEventListener("click", () => {
  importDialog.close();
  openTeacher();
});
$("teacher-open").addEventListener("click", openTeacher);
$("teacher-lesson").addEventListener("change", () => teacherWrite(() => loadTeacher($("teacher-lesson").value)));
$("teacher-group").addEventListener("change", drawTeacherGroup);
$("trim-form").addEventListener("submit", (event) => {
  event.preventDefault();
  if (!teacher.group) return;
  teacherWrite(async () => {
    await saveTeacherGroup();
    if (!teacher.lesson.draft) teacherDialog.close();
    else status($("teacher-status"), "已保存这段录音。");
  });
});
$("teacher-close").addEventListener("click", () => teacherWrite(async () => {
  if (changedTimes()) await saveTeacherGroup();
  teacherDialog.close();
}));
$("teacher-publish").addEventListener("click", () => teacherWrite(async () => {
  if (changedTimes()) await saveTeacherGroup();
  await post(`/api/lessons/${teacher.lesson.id}/publish`, {});
  teacherDialog.close();
  await loadLibrary();
}));
$("regroup-save").addEventListener("click", () => teacherWrite(async () => {
  const { lesson } = teacher;
  const question = Number($("regroup-question").value);
  const value = $("regroup-target").value;
  if (!value) throw new Error("请选择要移动到的录音片段。");
  teacher.lesson = await post(`/api/lessons/${lesson.id}/regroup`, { question, target: value === "new" ? null : Number(value) });
  drawTeacher(teacher.lesson.questions[question].group);
  if (!lesson.draft && state.lesson?.id === lesson.id) await openLesson(lesson.id, state.question);
  status($("teacher-status"), "已保存小题归属。");
}));
$("preview").addEventListener("click", previewTrim);
for (const name of ["a", "b"]) {
  $("mark-" + name).addEventListener("click", () => {
    if (Number.isFinite(source.duration)) $("trim-" + name).value = source.currentTime.toFixed(2);
  });
}
source.addEventListener("timeupdate", () => {
  if (state.previewEnd !== null && source.currentTime >= state.previewEnd) {
    source.pause();
    state.previewEnd = null;
  }
});
source.addEventListener("loadedmetadata", () => { source.currentTime = teacher.group?.start ?? 0; });
teacherDialog.addEventListener("close", () => {
  state.previewEnd = null;
  source.pause();
  source.removeAttribute("src");
  source.load();
});

(async function start() {
  try {
    if (offlineLessons) {
      for (const id of ["import-open", "teacher-open"]) $(id).hidden = true;
      $("offline-status").hidden = false;
    }
    await loadLibrary();
    $("system-status").textContent = "";
  } catch (error) {
    $("system-status").textContent = `读取课堂失败。${error.message}`;
  }
})();
