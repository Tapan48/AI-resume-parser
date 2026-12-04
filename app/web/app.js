// Resume Parser AI: single-page UI on top of the /api/v1 endpoints.
//
// Security note: resume text and AI output are untrusted, so the DOM is built with
// createElement/textContent only (never as markup), and the page is served with a strict CSP.
"use strict";

const API = "/api/v1";
const MAX_UPLOAD_BYTES = 5 * 1024 * 1024;
const JD_MIN = 50;
const JD_MAX = 20000;

const SAMPLE_JD = `Backend Engineer

We are looking for a backend engineer to build and scale our APIs.

Requirements:
- 3+ years of Python experience
- Strong knowledge of FastAPI or Django
- Experience with PostgreSQL
- Docker

Nice to have: Kubernetes, AWS.`;

const SKILL_GROUPS = {
  programming_language: "Languages",
  framework_library: "Frameworks & libraries",
  database: "Databases",
  cloud_devops: "Cloud & DevOps",
  tool: "Tools",
  soft_skill: "Soft skills",
  other: "Other",
};

const state = { resume: null, busy: false, matchId: null };

// ---- DOM helpers ---------------------------------------------------------------------------

const $ = (id) => document.getElementById(id);

function el(tag, props, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? "" : String(value));
  }
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

function fill(container, ...children) {
  container.replaceChildren(...children.flat(Infinity).filter(Boolean));
}

function formatDate(iso) {
  return new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

function formatBytes(n) {
  return n < 1024 * 1024 ? `${Math.round(n / 1024)} KB` : `${(n / 1024 / 1024).toFixed(1)} MB`;
}

function band(score) {
  if (score >= 75) return "strong";
  if (score >= 50) return "partial";
  return "weak";
}

const VERDICT = { strong: "Strong match", partial: "Partial match", weak: "Weak match" };

// ---- API -----------------------------------------------------------------------------------

class ApiError extends Error {
  constructor(status, body) {
    const error = (body && body.error) || {};
    super(error.message || `Request failed (HTTP ${status}).`);
    this.status = status;
    this.code = error.code || (status ? `HTTP_${status}` : "NETWORK_ERROR");
    this.details = error.details || {};
    this.requestId = body && body.request_id;
  }
}

async function api(path, options = {}) {
  let response;
  try {
    response = await fetch(API + path, options);
  } catch {
    throw new ApiError(0, { error: { message: "Could not reach the server. Is it running?" } });
  }
  const text = await response.text();
  let body = null;
  if (text) {
    try {
      body = JSON.parse(text);
    } catch {
      body = null;
    }
  }
  if (!response.ok) throw new ApiError(response.status, body);
  return { status: response.status, body };
}

// ---- Notices -------------------------------------------------------------------------------

function loadingNotice(message) {
  return el("div", { class: "notice info" }, el("span", { class: "spinner", "aria-hidden": "true" }), el("div", { class: "notice-body" }, message));
}

function successNotice(message) {
  return el("div", { class: "notice success" }, el("div", { class: "notice-body" }, message));
}

function errorNotice(err, action) {
  const detail = validationDetail(err);
  return el(
    "div",
    { class: "notice error", role: "alert" },
    el(
      "div",
      { class: "notice-body" },
      el("strong", {}, err.message),
      detail && el("span", {}, detail),
      el("span", { class: "code" }, err.code, err.requestId ? ` · request ${err.requestId}` : ""),
      action && el("div", { class: "actions" }, action),
    ),
  );
}

function validationDetail(err) {
  const errors = err.details && err.details.errors;
  if (!Array.isArray(errors) || !errors.length) return null;
  return errors.map((e) => `${(e.loc || []).slice(1).join(".") || "request"}: ${e.msg}`).join("; ");
}

function setBusy(busy) {
  state.busy = busy;
  $("dropzone").classList.toggle("disabled", busy);
  $("file-input").disabled = busy;
  $("sample-jd").disabled = busy;
  document.querySelectorAll(".item-main, .icon-btn").forEach((b) => (b.disabled = busy));
  updateMatchButton();
}

// ---- Tabs ----------------------------------------------------------------------------------

function selectTab(name) {
  for (const tab of ["upload", "saved"]) {
    const selected = tab === name;
    const button = $(`tab-${tab}`);
    button.setAttribute("aria-selected", String(selected));
    button.tabIndex = selected ? 0 : -1;
    $(`pane-${tab}`).hidden = !selected;
  }
  if (name === "saved") loadSavedResumes();
}

// ---- Resumes -------------------------------------------------------------------------------

async function uploadFile(file) {
  if (!file || state.busy) return;
  const status = $("resume-status");
  const isPdf = file.type === "application/pdf" || /\.pdf$/i.test(file.name);
  if (!isPdf) {
    fill(status, errorNotice(new ApiError(415, { error: { code: "UNSUPPORTED_FILE_TYPE", message: "Please choose a PDF file." } })));
    return;
  }
  if (file.size > MAX_UPLOAD_BYTES) {
    fill(status, errorNotice(new ApiError(413, { error: { code: "FILE_TOO_LARGE", message: `That file is ${formatBytes(file.size)}; the limit is 5 MB.` } })));
    return;
  }

  setBusy(true);
  fill(status, loadingNotice(`Reading "${file.name}" and extracting its details with AI. This usually takes 10–30 seconds.`));
  const form = new FormData();
  form.append("file", file);
  try {
    const { status: code, body } = await api("/resumes", { method: "POST", body: form });
    const note = code === 200 ? "This exact file was parsed before, so the saved result was reused." : "Resume parsed.";
    selectResume(body, note);
  } catch (err) {
    const resumeId = err.details && err.details.resume_id;
    const retry = resumeId && el("button", { type: "button", class: "small", onclick: () => reparse(resumeId) }, "Retry parsing");
    fill(status, errorNotice(err, retry));
    clearResume();
  } finally {
    setBusy(false);
    $("file-input").value = "";
  }
}

async function reparse(resumeId) {
  if (state.busy) return;
  setBusy(true);
  fill($("resume-status"), loadingNotice("Running AI parsing again…"));
  try {
    const { body } = await api(`/resumes/${resumeId}/reparse`, { method: "POST" });
    selectResume(body, "Resume parsed.");
  } catch (err) {
    fill($("resume-status"), errorNotice(err, el("button", { type: "button", class: "small", onclick: () => reparse(resumeId) }, "Try again")));
  } finally {
    setBusy(false);
  }
}

async function openResume(resumeId) {
  if (state.busy) return;
  fill($("resume-status"), loadingNotice("Loading resume…"));
  try {
    const { body } = await api(`/resumes/${resumeId}`);
    selectResume(body);
  } catch (err) {
    fill($("resume-status"), errorNotice(err));
  }
}

async function deleteResume(resume) {
  if (state.busy) return;
  if (!window.confirm(`Delete "${resume.original_filename}" and all its match results?`)) return;
  try {
    await api(`/resumes/${resume.id}`, { method: "DELETE" });
    if (state.resume && state.resume.id === resume.id) {
      clearResume();
      fill($("resume-status"));
    }
    loadSavedResumes();
  } catch (err) {
    fill($("resume-status"), errorNotice(err));
  }
}

async function loadSavedResumes() {
  const list = $("saved-list");
  fill(list, el("li", {}, loadingNotice("Loading saved resumes…")));
  $("saved-empty").hidden = true;
  try {
    const { body } = await api("/resumes?limit=50");
    $("saved-empty").hidden = body.items.length > 0;
    fill(list, body.items.map(savedItem));
  } catch (err) {
    fill(list, el("li", {}, errorNotice(err)));
  }
}

function savedItem(resume) {
  const selected = state.resume && state.resume.id === resume.id;
  return el(
    "li",
    { class: `saved-item${selected ? " selected" : ""}`, "data-id": resume.id },
    el(
      "button",
      { type: "button", class: "item-main", onclick: () => openResume(resume.id) },
      el(
        "span",
        { class: "item-text" },
        el("span", { class: "item-title" }, resume.original_filename),
        el("span", { class: "item-sub" }, `${formatDate(resume.created_at)} · ${resume.page_count} page${resume.page_count === 1 ? "" : "s"} · ${formatBytes(resume.file_size_bytes)}`),
      ),
      el("span", { class: `pill ${resume.status}` }, resume.status),
    ),
    el("button", { type: "button", class: "icon-btn", "aria-label": `Delete ${resume.original_filename}`, onclick: () => deleteResume(resume) }, "Delete"),
  );
}

function clearResume() {
  state.resume = null;
  state.matchId = null;
  $("results").hidden = true;
  $("profile").hidden = true;
  fill($("profile"));
  $("history").hidden = true;
  updateMatchButton();
}

function selectResume(resume, note) {
  if (!state.resume || state.resume.id !== resume.id) {
    // Results on screen belong to the previous resume.
    state.matchId = null;
    $("results").hidden = true;
    fill($("results-body"));
    fill($("match-status"));
  }
  state.resume = resume;
  const status = $("resume-status");
  if (resume.status !== "parsed") {
    const err = new ApiError(0, {
      error: {
        code: resume.error_code || "RESUME_NOT_PARSED",
        message: resume.error_message || `This resume is ${resume.status}; it can't be matched yet.`,
      },
    });
    fill(status, errorNotice(err, el("button", { type: "button", class: "small", onclick: () => reparse(resume.id) }, "Retry parsing")));
    $("profile").hidden = true;
    $("history").hidden = true;
  } else {
    fill(status, note ? successNotice(note) : null);
    renderProfile(resume);
    loadHistory();
  }
  document.querySelectorAll(".saved-item").forEach((li) => li.classList.toggle("selected", li.dataset.id === resume.id));
  updateMatchButton();
}

function renderProfile(resume) {
  const p = resume.parsed_data;
  const c = p.contact;
  const contactLine = [c.email, c.phone, c.location].filter(Boolean).join(" · ");
  const facts = [
    p.total_years_experience !== null && p.total_years_experience !== undefined && ["Experience", `${p.total_years_experience} yrs`],
    ["File", resume.original_filename],
    ["Model", resume.llm_model],
  ].filter(Boolean);

  const groups = {};
  for (const skill of p.skills) (groups[skill.category] ||= []).push(skill.name);

  const profile = $("profile");
  fill(
    profile,
    el(
      "div",
      { class: "profile-head" },
      el("div", {}, el("h3", {}, c.name || "Unnamed candidate"), contactLine && el("p", { class: "contact" }, contactLine)),
      el("span", { class: "pill parsed" }, "parsed"),
    ),
    el("div", { class: "facts" }, facts.map(([k, v]) => el("span", {}, `${k}: `, el("strong", {}, v)))),
    p.summary && el("p", {}, p.summary),
    p.skills.length > 0 &&
      el(
        "div",
        {},
        el("h4", { class: "section-title" }, `Skills (${p.skills.length})`),
        Object.entries(SKILL_GROUPS)
          .filter(([key]) => groups[key])
          .map(([key, label]) =>
            el("div", { class: "skill-group" }, el("span", { class: "skill-group-label" }, label), el("div", { class: "chips" }, groups[key].map((s) => el("span", { class: "chip" }, s)))),
          ),
      ),
    p.experience.length > 0 &&
      el(
        "div",
        {},
        el("h4", { class: "section-title" }, "Experience"),
        el(
          "ul",
          { class: "timeline" },
          p.experience.map((x) =>
            el(
              "li",
              {},
              el("div", { class: "role" }, x.title),
              el("div", { class: "where" }, [x.company, dateRange(x.start_date, x.is_current ? null : x.end_date, x.is_current)].filter(Boolean).join(" · ")),
              x.technologies.length > 0 && el("div", { class: "chips" }, x.technologies.map((t) => el("span", { class: "chip" }, t))),
            ),
          ),
        ),
      ),
    p.education.length > 0 &&
      el(
        "div",
        {},
        el("h4", { class: "section-title" }, "Education"),
        el(
          "ul",
          { class: "timeline" },
          p.education.map((e) =>
            el(
              "li",
              {},
              el("div", { class: "role" }, [e.degree, e.field_of_study].filter(Boolean).join(", ") || e.institution),
              el("div", { class: "where" }, [e.institution, dateRange(e.start_date, e.end_date, false), e.grade].filter(Boolean).join(" · ")),
            ),
          ),
        ),
      ),
    p.projects.length > 0 &&
      el("div", {}, el("h4", { class: "section-title" }, "Projects"), el("div", { class: "chips" }, p.projects.map((x) => el("span", { class: "chip" }, x.name)))),
    p.certifications.length > 0 &&
      el("div", {}, el("h4", { class: "section-title" }, "Certifications"), el("div", { class: "chips" }, p.certifications.map((x) => el("span", { class: "chip" }, x)))),
  );
  profile.hidden = false;
}

function dateRange(start, end, current) {
  if (!start && !end && !current) return null;
  return `${start || "?"} – ${current ? "Present" : end || "?"}`;
}

// ---- Matching ------------------------------------------------------------------------------

function jdLength() {
  return $("job-desc").value.trim().length;
}

function updateMatchButton() {
  const length = jdLength();
  const counter = $("jd-count");
  counter.textContent = `${length.toLocaleString()} / ${JD_MAX.toLocaleString()}`;
  counter.classList.toggle("over", length > JD_MAX);

  const ready = state.resume && state.resume.status === "parsed";
  let hint = "";
  if (!ready) hint = "Upload or select a parsed resume first.";
  else if (length < JD_MIN) hint = `Add a job description (at least ${JD_MIN} characters).`;
  else if (length > JD_MAX) hint = `The job description is too long (max ${JD_MAX.toLocaleString()} characters).`;
  $("match-hint").textContent = hint;
  $("match-hint").hidden = !hint;
  $("match-btn").disabled = state.busy || Boolean(hint);
}

async function submitMatch(event) {
  event.preventDefault();
  if (state.busy || $("match-btn").disabled) return;
  const payload = {
    resume_id: state.resume.id,
    job_title: $("job-title").value.trim() || null,
    job_description: $("job-desc").value.trim(),
  };
  setBusy(true);
  fill($("match-status"), loadingNotice("Comparing the resume with the job description. This usually takes 10–30 seconds."));
  try {
    const { body } = await api("/matches", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    fill($("match-status"));
    renderMatch(body);
    loadHistory();
  } catch (err) {
    fill($("match-status"), errorNotice(err));
  } finally {
    setBusy(false);
  }
}

async function openMatch(matchId) {
  if (state.busy) return;
  try {
    const { body } = await api(`/matches/${matchId}`);
    $("job-title").value = body.job_title || "";
    $("job-desc").value = body.job_description;
    updateMatchButton();
    renderMatch(body);
    markSelectedHistory();
  } catch (err) {
    fill($("match-status"), errorNotice(err));
  }
}

async function loadHistory() {
  if (!state.resume) return;
  const resumeId = state.resume.id;
  try {
    const { body } = await api(`/resumes/${resumeId}/matches?limit=20`);
    if (!state.resume || state.resume.id !== resumeId) return; // selection changed meanwhile
    $("history").hidden = body.items.length === 0;
    fill(
      $("history-list"),
      body.items.map((m) =>
        el(
          "li",
          { class: "history-item", "data-id": m.id },
          el(
            "button",
            { type: "button", class: "item-main", onclick: () => openMatch(m.id) },
            el("span", { class: `score-badge ${band(m.match_score)}` }, m.match_score),
            el("span", { class: "item-text" }, el("span", { class: "item-title" }, m.job_title || "Untitled job"), el("span", { class: "item-sub" }, `${formatDate(m.created_at)} · ${m.llm_model}`)),
          ),
        ),
      ),
    );
    markSelectedHistory();
  } catch {
    $("history").hidden = true;
  }
}

function markSelectedHistory() {
  document.querySelectorAll(".history-item").forEach((li) => li.classList.toggle("selected", li.dataset.id === state.matchId));
}

function renderMatch(match) {
  state.matchId = match.id;
  const r = match.result;
  const level = band(r.score);
  const b = r.score_breakdown;

  const ring = el(
    "div",
    { class: `score-ring ${level}`, role: "img", "aria-label": `Match score ${r.score} out of 100` },
    el("div", { class: "score-inner" }, el("div", {}, el("div", { class: "score-value" }, r.score), el("div", { class: "score-label" }, "of 100"))),
  );
  ring.style.setProperty("--p", String(r.score)); // CSSOM, allowed under the page's CSP

  fill(
    $("results-body"),
    el(
      "div",
      { class: "result-top" },
      ring,
      el(
        "div",
        { class: "result-summary" },
        el("div", { class: `verdict ${level}` }, VERDICT[level], r.job_title ? ` for ${r.job_title}` : ""),
        el(
          "div",
          { class: "breakdown" },
          ratio("Required", b.required_matched, b.required_total, b.required_weight),
          ratio("Preferred", b.preferred_matched, b.preferred_total, b.preferred_weight),
          b.responsibilities_total > 0 && ratio("Job duties", b.responsibilities_matched, b.responsibilities_total, b.responsibility_weight),
        ),
      ),
    ),
    el("p", { class: "explanation" }, r.explanation),
    el(
      "div",
      { class: "columns" },
      el(
        "div",
        { class: "column" },
        el("h3", {}, "Matching skills", el("span", { class: "count" }, `(${r.matching_skills.length})`)),
        r.matching_skills.length
          ? el("div", { class: "req-list" }, qualificationsFirst(r.matching_skills).map((s) => requirement(s, "matched")))
          : el("p", { class: "empty" }, "No requirements matched."),
      ),
      el(
        "div",
        { class: "column" },
        el("h3", {}, "Missing skills", el("span", { class: "count" }, `(${r.missing_skills.length})`)),
        r.missing_skills.length
          ? el("div", { class: "req-list" }, qualificationsFirst(r.missing_skills).map((s) => requirement(s, "missing")))
          : el("p", { class: "empty" }, "Nothing missing."),
      ),
    ),
    r.relevant_experience.length > 0 &&
      el(
        "div",
        {},
        el("h4", { class: "section-title" }, "Relevant experience"),
        el(
          "div",
          { class: "experience-list" },
          r.relevant_experience.map((x) =>
            el("div", { class: "experience-card" }, el("div", { class: "role" }, `${x.title} · ${x.company}`), el("p", {}, x.relevance), el("blockquote", {}, x.resume_evidence)),
          ),
        ),
      ),
    r.warnings.length > 0 &&
      el(
        "div",
        { class: "warnings" },
        el("strong", {}, "Some AI findings were adjusted because their quotes couldn't be verified:"),
        el("ul", {}, r.warnings.map((w) => el("li", {}, w))),
      ),
    el("p", { class: "result-meta" }, `Analyzed ${formatDate(match.created_at)} with ${match.llm_model} (prompt ${match.prompt_version}).`),
  );
  $("results").hidden = false;
  $("results").scrollIntoView({ behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "start" });
}

function ratio(label, matched, total, weight) {
  const bar = el("div", { class: "bar" }, el("span"));
  bar.firstChild.style.width = total ? `${Math.round((matched / total) * 100)}%` : "0%";
  return el(
    "div",
    {},
    el("div", {}, `${label}: `, el("strong", {}, total ? `${matched}/${total}` : "none listed"), el("span", { class: "muted" }, ` · ${Math.round(weight * 100)}% of score`)),
    bar,
  );
}

const isDuty = (item) => item.kind === "responsibility";

// Qualifications (what the job requires up front) before job duties; order within each kept.
function qualificationsFirst(items) {
  return [...items.filter((i) => !isDuty(i)), ...items.filter(isDuty)];
}

function requirement(item, kind) {
  const label = isDuty(item) ? "job duty" : item.importance;
  return el(
    "details",
    { class: "req" },
    el("summary", {}, el("span", { class: "req-name" }, item.skill), el("span", { class: `pill ${isDuty(item) ? "duty" : item.importance}` }, label)),
    el(
      "div",
      { class: "req-body" },
      kind === "matched" && el("div", {}, el("span", { class: "quote-label" }, "From the resume"), el("blockquote", {}, item.resume_evidence)),
      el("div", {}, el("span", { class: "quote-label" }, "From the job description"), el("blockquote", { class: "jd" }, item.jd_evidence)),
    ),
  );
}

// ---- Wiring --------------------------------------------------------------------------------

function init() {
  const dropzone = $("dropzone");
  $("file-input").addEventListener("change", (e) => uploadFile(e.target.files[0]));
  for (const type of ["dragenter", "dragover"]) {
    dropzone.addEventListener(type, (e) => {
      e.preventDefault();
      if (!state.busy) dropzone.classList.add("dragover");
    });
  }
  for (const type of ["dragleave", "drop"]) {
    dropzone.addEventListener(type, () => dropzone.classList.remove("dragover"));
  }
  dropzone.addEventListener("drop", (e) => {
    e.preventDefault();
    uploadFile(e.dataTransfer.files[0]);
  });

  $("tab-upload").addEventListener("click", () => selectTab("upload"));
  $("tab-saved").addEventListener("click", () => selectTab("saved"));
  document.querySelector(".tabs").addEventListener("keydown", (e) => {
    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
    const next = $("tab-upload").getAttribute("aria-selected") === "true" ? "saved" : "upload";
    selectTab(next);
    $(`tab-${next}`).focus();
  });

  $("job-desc").addEventListener("input", updateMatchButton);
  $("sample-jd").addEventListener("click", () => {
    $("job-title").value = "Backend Engineer";
    $("job-desc").value = SAMPLE_JD;
    updateMatchButton();
  });
  $("match-form").addEventListener("submit", submitMatch);
  updateMatchButton();
}

document.addEventListener("DOMContentLoaded", init);
