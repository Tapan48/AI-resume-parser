// AI Resume Parser: single-page UI on top of the /api/v1 endpoints.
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

const state = { resume: null, busy: false, matchId: null, user: null, mode: "approval", wantAdmin: false, inviteToken: null, adminRefresh: null };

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
  const token = getToken();
  const headers = { ...(options.headers || {}) };
  if (token) headers.Authorization = `Bearer ${token}`;
  let response;
  try {
    response = await fetch(API + path, { ...options, headers });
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
  if (!response.ok) {
    const err = new ApiError(response.status, body);
    // A rejected token means the session is over (expired, or the account is gone).
    if (response.status === 401 && token && path !== "/auth/login") {
      signOut(errorNotice(err));
    }
    throw err;
  }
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

// ---- Accounts ------------------------------------------------------------------------------
//
// The bearer token lives in sessionStorage: it survives a reload but not closing the tab, and
// it is never put in a cookie (so no CSRF) or in the URL.

const TOKEN_KEY = "resume-parser-token";
const VIEWS = ["auth", "invite", "admin", "app"];

function getToken() {
  return sessionStorage.getItem(TOKEN_KEY);
}

function showView(name) {
  for (const view of VIEWS) $(`${view}-view`).hidden = view !== name;
  const signedIn = Boolean(state.user);
  $("whoami").hidden = !signedIn;
  $("signout-btn").hidden = !signedIn;
  $("admin-btn").hidden = !(signedIn && state.user.is_admin && name !== "admin");
}

function selectAuthTab(name) {
  for (const tab of ["signin", "join"]) {
    const selected = tab === name;
    $(`tab-${tab}`).setAttribute("aria-selected", String(selected));
    $(`tab-${tab}`).tabIndex = selected ? 0 : -1;
    $(`pane-${tab}`).hidden = !selected;
  }
  fill($("auth-status"));
}

async function showSignIn(message) {
  showView("auth");
  selectAuthTab("signin");
  if (message) fill($("auth-status"), message);
  try {
    const { body } = await api("/auth/config");
    state.mode = body.registration_mode;
  } catch {
    state.mode = "approval";
  }
  // "approval": ask the owner; "open": sign up directly; "closed": sign in only.
  $("tab-join").hidden = state.mode === "closed";
  $("tab-join").textContent = state.mode === "open" ? "Create account" : "Request access";
  $("request-form").hidden = state.mode !== "approval";
  $("open-register-form").hidden = state.mode !== "open";
}

async function enterApp(token) {
  if (token) sessionStorage.setItem(TOKEN_KEY, token);
  try {
    const { body } = await api("/auth/me");
    state.user = body;
  } catch (err) {
    if (err.status !== 401) showSignIn(errorNotice(err));
    return;
  }
  $("whoami").textContent = state.user.email;
  $("whoami").title = state.user.email;
  if (state.wantAdmin && state.user.is_admin) showAdmin();
  else showView("app");
  state.wantAdmin = false;
}

function signOut(message) {
  sessionStorage.removeItem(TOKEN_KEY);
  state.user = null;
  // Don't leave the previous user's data on screen.
  clearResume();
  fill($("resume-status"));
  fill($("match-status"));
  fill($("saved-list"));
  fill($("admin-list"));
  $("job-title").value = "";
  $("job-desc").value = "";
  selectTab("upload");
  if (location.hash) history.replaceState(null, "", "/");
  showSignIn(message);
}

async function submitForm(event, button, work) {
  event.preventDefault();
  if (button.disabled) return;
  button.disabled = true;
  try {
    await work();
  } finally {
    button.disabled = false;
  }
}

function signIn(event) {
  const button = event.target.querySelector("button[type=submit]");
  return submitForm(event, button, async () => {
    fill($("auth-status"), loadingNotice("Signing in…"));
    try {
      const { body } = await api("/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email: $("signin-email").value, password: $("signin-password").value }),
      });
      $("signin-password").value = "";
      fill($("auth-status"));
      await enterApp(body.access_token);
    } catch (err) {
      fill($("auth-status"), errorNotice(err));
    }
  });
}

function requestAccess(event) {
  const button = event.target.querySelector("button[type=submit]");
  return submitForm(event, button, async () => {
    fill($("auth-status"), loadingNotice("Sending your request…"));
    try {
      const { body } = await api("/auth/access-requests", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email: $("request-email").value }),
      });
      fill($("auth-status"), successNotice(body.message));
      $("request-email").value = "";
    } catch (err) {
      fill($("auth-status"), errorNotice(err));
    }
  });
}

function registerOpen(event) {
  const button = event.target.querySelector("button[type=submit]");
  return submitForm(event, button, async () => {
    fill($("auth-status"), loadingNotice("Creating your account…"));
    try {
      const { body } = await api("/auth/register", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email: $("open-email").value, password: $("open-password").value }),
      });
      $("open-password").value = "";
      fill($("auth-status"));
      await enterApp(body.access_token);
    } catch (err) {
      fill($("auth-status"), errorNotice(err));
    }
  });
}

async function showInvite(token) {
  state.inviteToken = token;
  // Take the token out of the address bar (and browser history) right away.
  history.replaceState(null, "", "/");
  showView("invite");
  $("invite-form").hidden = true;
  fill($("invite-status"), loadingNotice("Checking your invitation…"));
  try {
    const { body } = await api("/auth/invitations/validate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ token }),
    });
    $("invite-email").value = body.email;
    fill($("invite-status"), el("p", { class: "muted" }, `Invitation for ${body.email}. The link works until ${formatDate(body.expires_at)}.`));
    $("invite-form").hidden = false;
    $("invite-password").focus();
  } catch (err) {
    const back = el("button", { type: "button", class: "small", onclick: () => showSignIn() }, "Go to sign in");
    fill($("invite-status"), errorNotice(err, back));
  }
}

function registerInvited(event) {
  const button = event.target.querySelector("button[type=submit]");
  return submitForm(event, button, async () => {
    const password = $("invite-password").value;
    if (password !== $("invite-confirm").value) {
      fill($("invite-status"), errorNotice(new ApiError(0, { error: { code: "PASSWORD_MISMATCH", message: "The passwords don't match." } })));
      return;
    }
    fill($("invite-status"), loadingNotice("Creating your account…"));
    try {
      const { body } = await api("/auth/register", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email: $("invite-email").value, password, token: state.inviteToken }),
      });
      state.inviteToken = null;
      $("invite-password").value = "";
      $("invite-confirm").value = "";
      await enterApp(body.access_token);
    } catch (err) {
      fill($("invite-status"), errorNotice(err));
    }
  });
}

// ---- Admin: access requests ----------------------------------------------------------------

const REQUEST_STATUS = { pending: "waiting", approved: "invited", rejected: "rejected", registered: "registered" };
const EMAIL_KIND = { notification: "Email to you", invitation: "Invitation" };
const IN_FLIGHT = new Set(["pending", "sending", "retrying"]);

function showAdmin() {
  showView("admin");
  loadAdmin();
}

async function loadAdmin() {
  const filter = $("admin-filter").value;
  fill($("admin-status"), loadingNotice("Loading requests…"));
  try {
    const { body } = await api(`/admin/access-requests?limit=200${filter ? `&status=${filter}` : ""}`);
    fill($("admin-status"));
    $("admin-empty").hidden = body.items.length > 0;
    fill($("admin-list"), body.items.map(adminItem));
    // Emails are sent just after the response; look again shortly to show how it went.
    const sending = body.items.some((r) => r.deliveries.some((d) => IN_FLIGHT.has(d.status)));
    clearTimeout(state.adminRefresh);
    if (sending) state.adminRefresh = setTimeout(() => !$("admin-view").hidden && loadAdmin(), 3000);
  } catch (err) {
    fill($("admin-status"), errorNotice(err));
  }
}

function adminItem(request) {
  const actions = [];
  if (request.status !== "registered") {
    const label = request.status === "approved" ? "Resend invitation" : "Approve";
    actions.push(el("button", { type: "button", class: "small", onclick: () => adminAction(`/admin/access-requests/${request.id}/approve`) }, label));
  }
  if (request.status === "pending" || request.status === "approved") {
    actions.push(el("button", { type: "button", class: "small", onclick: () => adminAction(`/admin/access-requests/${request.id}/reject`) }, "Reject"));
  }
  const latest = {};
  for (const d of request.deliveries) latest[d.kind] = d; // oldest first, so the last one wins
  // Retry only while the email still matters (the server refuses it otherwise).
  const stillWanted = { notification: request.status === "pending", invitation: request.status === "approved" };
  const deliveries = Object.values(latest).map((d) => {
    const failed = d.status === "failed" && stillWanted[d.kind];
    return el(
      "span",
      { class: failed ? "bad" : null },
      `${EMAIL_KIND[d.kind]}: ${d.status}${d.attempts > 1 ? ` (${d.attempts} tries)` : ""}`,
      failed && d.error && el("span", { class: "delivery-error" }, d.error),
      failed && el("button", { type: "button", class: "small", onclick: () => adminAction(`/admin/access-emails/${d.id}/retry`) }, "Retry"),
    );
  });
  return el(
    "li",
    { class: "admin-item" },
    el(
      "div",
      { class: "item-text" },
      el("span", { class: "item-title" }, request.email),
      el("span", { class: "item-sub" }, `Asked ${formatDate(request.created_at)}${request.expires_at && request.status === "approved" ? ` · link valid until ${formatDate(request.expires_at)}` : ""}`),
      deliveries.length > 0 && el("div", { class: "deliveries" }, deliveries),
    ),
    el("div", { class: "form-actions" }, el("span", { class: `pill ${request.status}` }, REQUEST_STATUS[request.status]), actions),
  );
}

async function adminAction(path) {
  document.querySelectorAll("#admin-list button").forEach((b) => (b.disabled = true));
  try {
    await api(path, { method: "POST" });
  } catch (err) {
    fill($("admin-status"), errorNotice(err));
    document.querySelectorAll("#admin-list button").forEach((b) => (b.disabled = false));
    return;
  }
  await loadAdmin();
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

  // Accounts
  $("tab-signin").addEventListener("click", () => selectAuthTab("signin"));
  $("tab-join").addEventListener("click", () => selectAuthTab("join"));
  $("signin-form").addEventListener("submit", signIn);
  $("request-form").addEventListener("submit", requestAccess);
  $("open-register-form").addEventListener("submit", registerOpen);
  $("invite-form").addEventListener("submit", registerInvited);
  $("signout-btn").addEventListener("click", () => signOut());
  $("admin-btn").addEventListener("click", showAdmin);
  $("admin-back").addEventListener("click", () => showView("app"));
  $("admin-refresh").addEventListener("click", loadAdmin);
  $("admin-filter").addEventListener("change", loadAdmin);

  route();
  window.addEventListener("hashchange", route);
}

// Where to go: an invitation link, the admin panel, an existing session, or sign in.
function route() {
  const invite = location.hash.match(/^#invite=([0-9a-f]{64})$/);
  state.wantAdmin = location.hash === "#admin";
  if (invite) showInvite(invite[1]);
  else if (state.user && state.wantAdmin && state.user.is_admin) showAdmin();
  else if (state.user) showView("app");
  else if (getToken()) enterApp();
  else showSignIn();
}

document.addEventListener("DOMContentLoaded", init);
