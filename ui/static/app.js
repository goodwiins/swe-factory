// The factory UI: hash routes, GET requests only, and views built as DOM
// nodes. File text reaches the page through text nodes or render.js.
(function (root) {
  "use strict";

  const FILE_REFRESH_MS = 15000;
  const PENDING_RETRY_MS = 2000;
  const FILE_VIEWS = ["jobs", "job", "verifier", "parallel"];

  // ------------------------------------------------------------ helpers --

  function h(tag, attrs, ...kids) {
    const e = root.document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === null || v === undefined || v === false) continue;
      e.setAttribute(k, v === true ? "" : String(v));
    }
    for (const kid of kids.flat(Infinity)) {
      if (kid === null || kid === undefined || kid === false) continue;
      e.appendChild(
        typeof kid === "object" ? kid : root.document.createTextNode(String(kid)),
      );
    }
    return e;
  }

  function dash(v) {
    return v === null || v === undefined || v === "" ? "-" : String(v);
  }

  function fmtAge(s) {
    if (s === null || s === undefined) return "-";
    const sec = Math.max(0, Math.floor(s));
    if (sec < 60) return sec + "s";
    const min = Math.floor(sec / 60);
    if (min < 60) return min + "m";
    const hr = Math.floor(min / 60);
    if (hr < 24) return hr + "h " + (min % 60) + "m";
    return Math.floor(hr / 24) + "d " + (hr % 24) + "h";
  }

  function fmtTime(epoch) {
    if (!epoch) return "-";
    return new Date(epoch * 1000).toLocaleString();
  }

  function untilText(epoch) {
    const left = epoch - Date.now() / 1000;
    return left > 0 ? "in " + fmtAge(left) : "passed";
  }

  const JOB_ID = /^[A-Za-z0-9][A-Za-z0-9._-]{0,120}$/;

  // A job id as a link to its page; any other text stays plain.
  function jobLink(id) {
    return typeof id === "string" && JOB_ID.test(id) ? h("a", { href: "#/jobs/" + id }, id) : dash(id);
  }

  function compact(v) {
    if (v === null || v === undefined) return "-";
    return typeof v === "object" ? JSON.stringify(v) : String(v);
  }

  const VERDICT_CLASS = {
    PASS: "v-pass",
    APPROVE: "v-pass",
    CHANGES: "v-changes",
    FAIL: "v-changes",
    INCONCLUSIVE: "v-inconclusive",
    ESCALATE: "v-escalated",
    merged: "v-pass",
    "pr-open": "v-pass",
    escalated: "v-escalated",
    blocked: "v-warn",
    closed: "v-muted",
    abandoned: "v-muted",
  };

  function badge(value) {
    const cls = VERDICT_CLASS[value] || "v-active";
    return h("span", { class: "badge " + cls }, dash(value));
  }

  function table(headers, rows) {
    return h(
      "table",
      null,
      h("thead", null, h("tr", null, headers.map((x) => (x && x.tagName === "TH" ? x : h("th", null, x))))),
      h(
        "tbody",
        null,
        rows.map((cells) => h("tr", null, cells.map((c) => h("td", null, c)))),
      ),
    );
  }

  function keyValues(obj) {
    return table(
      ["Field", "Value"],
      Object.entries(obj || {}).map(([k, v]) => [k, h("span", { class: "mono" }, compact(v))]),
    );
  }

  function nowS() {
    return Date.now() / 1000;
  }

  // "updated 2m ago · refresh available in 40s"; the exact times sit in
  // the tooltip.
  function asOf(cmd) {
    if (!cmd.as_of) return h("p", { class: "asof" }, "not read yet");
    const now = nowS();
    const wait = cmd.next_refresh_at ? cmd.next_refresh_at - now : 0;
    return h(
      "p",
      {
        class: "asof",
        title: "read at " + fmtTime(cmd.as_of) + "; next refresh possible at " + fmtTime(cmd.next_refresh_at),
      },
      "updated " + fmtAge(now - cmd.as_of) + " ago · " +
        (cmd.running ? "refreshing now" : "refresh available " + (wait > 0 ? "in " + fmtAge(wait) : "now")),
    );
  }

  // The server's first run of a command is still going: no answer yet.
  function isLoading(cmd) {
    return Boolean(cmd) && cmd.status === "loading";
  }

  // The helper's stderr can hold a traceback, paths and values: the page
  // never shows it, only names the command that prints it in a terminal.
  function stderrNote(cmd, command) {
    return cmd.stderr
      ? h(
          "p",
          { class: "note" },
          "The helper wrote more on stderr. It is not shown here: run ",
          h("code", null, command),
          " in a terminal to read it.",
        )
      : null;
  }

  function exitText(cmd) {
    return cmd.exit !== null && cmd.exit !== undefined ? " (exit " + cmd.exit + ")" : "";
  }

  // `command`: the helper command the view runs, as typed in a terminal.
  function commandStatus(cmd, command) {
    if (cmd.status === "answer") return null;
    if (isLoading(cmd)) {
      return h("p", { class: "note loading" }, "Reading… this page fills in when the answer arrives.");
    }
    return [
      h("p", { class: "error" }, command + ": " + (cmd.status || "no answer") + (cmd.error ? ": " + cmd.error : "") + exitText(cmd)),
      stderrNote(cmd, command),
    ];
  }

  function refreshButton(actions) {
    const b = h("button", { type: "button" }, "Refresh");
    if (actions && actions.refresh) {
      b.addEventListener("click", () => {
        // The view redraws when the answer lands.
        b.disabled = true;
        b.textContent = "Refreshing…";
        actions.refresh();
      });
    }
    return h("div", { class: "controls" }, b);
  }

  // -------------------------------------------------------------- views --

  // A link out of the UI: only an https URL the server built, opened in a
  // new tab with no opener and no referrer. Anything else shows as text.
  function extLink(url, text) {
    if (typeof url !== "string" || !url.startsWith("https://")) return text;
    return h("a", { href: url, target: "_blank", rel: "noopener noreferrer" }, text);
  }

  function prLink(r) {
    return r.pr ? extLink(r.pr_url, "#" + r.pr) : "-";
  }

  // A PR's GitHub checks in a few characters: the worst state first.
  const CI_LOOK = {
    fail: ["v-changes", "✗", "failing"],
    pending: ["v-inconclusive", "●", "running"],
    pass: ["v-pass", "✓", "passed"],
    unavailable: ["v-muted", "?", "checks unavailable"],
    none: ["v-muted", "–", "no checks"],
  };

  function ciCounts(c) {
    const n = c.counts || {};
    return ["fail", "pending", "pass", "skipped"]
      .filter((k) => n[k])
      .map((k) => n[k] + " " + (k === "fail" ? "failing" : k === "pending" ? "running" : k === "pass" ? "passed" : "skipped"))
      .join(", ");
  }

  // Why one failing Actions check failed (readers.failures), or null.
  function failureOf(x) {
    return x && x.state === "fail" && x.failure && typeof x.failure === "object" ? x.failure : null;
  }

  // At most n characters, split by code point so an emoji is never broken.
  function cut(s, n) {
    const a = Array.from(String(s));
    return a.length > n ? a.slice(0, n - 1).join("") + "…" : a.join("");
  }

  // The reason in a line of text, or null when there is none to give.
  function whyText(x) {
    const f = failureOf(x);
    if (!f) return null;
    if (f.pending) return "details pending";
    if (f.error) return "details unavailable: " + f.error;
    const msg = (f.messages || [])[0];
    if (f.not_started) return "not started" + (msg ? ": " + msg : "");
    if (f.step) return 'step "' + f.step + '"' + (msg ? ": " + msg : "");
    return msg || null;
  }

  // The job page's Why cell: what the reason says, as text nodes.
  function whyCell(x) {
    const f = failureOf(x);
    if (!f) return dash(null);
    if (f.pending) return h("span", { class: "v-muted" }, "details pending");
    if (f.error) return h("span", { class: "v-muted" }, "details unavailable: " + f.error);
    const msg = (f.messages || [])[0];
    if (!f.not_started && !f.step && !msg) return dash(null);
    const note = msg ? h("div", { class: "why-msg", title: msg }, cut(msg, 300)) : null;
    if (f.not_started) return h("div", null, h("span", { class: "badge v-inconclusive" }, "not started"), note);
    return h("div", null, f.step ? "step: " + f.step : null, note);
  }

  function ciBadge(r) {
    const c = r.checks;
    if (!c || !Object.hasOwn(CI_LOOK, c.state)) return null;
    const [cls, mark, word] = CI_LOOK[c.state];
    const n = (c.counts || {})[c.state];
    const failing = (c.checks || []).filter((x) => x.state === "fail");
    const lines = failing.map((x) => {
      const why = whyText(x);
      return cut(why ? x.name + ": " + why : x.name, 200);
    });
    const tip = "GitHub checks: " + (ciCounts(c) || word) + (lines.length ? "\n" + lines.join("\n") : "");
    // Every failing job never ran (a billing lock, say): say that, not a count.
    const notStarted =
      c.state === "fail" && failing.length > 0 && failing.length === n &&
      failing.every((x) => (failureOf(x) || {}).not_started === true);
    const label = mark + " " + (notStarted ? "not started" : n == null || c.state === "pass" || c.state === "none" ? word : n + " " + word);
    const url = typeof r.pr_url === "string" ? r.pr_url + "/checks" : null;
    return h("span", { class: "ci " + cls, title: tip }, extLink(url, label));
  }

  function prCell(r) {
    const b = r.pr ? ciBadge(r) : null;
    return b ? h("div", null, prLink(r), h("div", null, b)) : prLink(r);
  }

  // The job page's list of checks, worst first, each linked to its run.
  function checksBlock(r) {
    const c = r.checks;
    if (!c || !(c.checks || []).length) return null;
    return h(
      "details",
      { class: "fold checks", open: c.state === "fail" },
      h("summary", null, "GitHub checks: " + ciCounts(c) + (c.head ? " (head " + c.head + ")" : "")),
      table(
        ["State", "Workflow", "Check", "Why"],
        c.checks.map((x) => [
          h("span", { class: "badge " + CI_LOOK[x.state === "skipped" ? "none" : x.state][0] }, x.state),
          dash(x.workflow),
          extLink(x.url, x.name),
          whyCell(x),
        ]),
      ),
      c.more ? h("p", { class: "note" }, "+" + c.more + " more on GitHub") : null,
    );
  }

  function linearLink(r) {
    return r.linear ? extLink(r.linear_url, String(r.linear)) : "-";
  }

  // Why a session has no Remote Control link: [short reason, tooltip].
  const NO_LINK = {
    codex: ["Codex thread", "This job ran in a Codex thread."],
    ended: [
      "no link: not running here",
      "This session is not running on this Mac and its transcript here names no Remote Control id. " +
        "It has ended, runs on another Mac, or never had Remote Control on.",
    ],
    "rc-off": [
      "no link: Remote Control off",
      "This session is running on this Mac, but Remote Control is off, so there is no page on claude.ai to open.",
    ],
    unmatched: [
      "no link: session not found",
      "No session on this Mac matches this id from the parallel log. It ran on another Mac or its transcript is gone.",
    ],
    ambiguous: [
      "no link: id not unique",
      "More than one session on this Mac matches this id from the parallel log, so none is linked.",
    ],
  };

  // The Claude Code sessions that drove the job, newest first: a link to
  // each one's Remote Control page when known, else muted text that says
  // why there is none.
  function sessionLinks(list) {
    const out = [];
    list.slice(0, 3).forEach((s, i) => {
      if (i) out.push(", ");
      const label = "session " + s.short;
      const linked = typeof s.url === "string" && s.url.startsWith("https://");
      if (linked) {
        out.push(extLink(s.url, label));
        return;
      }
      const why = (Object.hasOwn(NO_LINK, s.why) && NO_LINK[s.why]) || ["no link", "No Remote Control link is known for this session."];
      out.push(h("span", { class: "v-muted", title: why[1] }, label + " (" + why[0] + ")"));
    });
    if (list.length > 3) out.push(" +" + (list.length - 3));
    return out;
  }

  function cachedLease(r) {
    return r.lease ? r.lease.host + ", beat " + fmtAge(r.lease_beat_age_s) + " ago" : null;
  }

  function leaseCell(r) {
    if (!r.live) return cachedLease(r) || "-";
    if (!r.lease_state) return "-";
    const cached = cachedLease(r);
    return r.lease_state + (cached ? " (cache: " + cached + ")" : "");
  }

  // The repo a job builds in. F list prints no repo, so a job with no
  // cache on this Mac has an unknown one.
  const UNKNOWN_REPO = "unknown";
  function repoKey(r) {
    return r.repo || UNKNOWN_REPO;
  }

  function repoTag(r) {
    if (r.repo) return h("span", { class: "repo", title: "Repo: " + r.repo }, r.repo);
    return h("span", { class: "repo v-muted", title: "F list names no repo and this Mac has no cache of this job" }, "repo ?");
  }

  function jobCell(r, isLive, multiRepo) {
    const link = r.group === "live-only" && !r.on_disk ? r.id : h("a", { href: "#/jobs/" + r.id }, r.id);
    let note = r.title || "";
    if (r.group === "live-only") {
      note = r.unreadable ? "job.json unreadable on this Mac" : r.on_disk ? "no job.json cache on this Mac" : "not on this Mac";
    }
    return h(
      "div",
      null,
      multiRepo ? [repoTag(r), " "] : null,
      link,
      h("div", { class: "title" }, note),
      isLive && r.live === false ? h("span", { class: "badge v-muted" }, "cache only") : null,
    );
  }

  // Repos whose PR checks could not be read, in one line each.
  function checksNote(status) {
    const bad = Object.entries(status || {}).filter(([, c]) => c && c.status !== "answer");
    if (!bad.length) return null;
    return bad.map(([slug, c]) =>
      isLoading(c)
        ? h("p", { class: "note loading" }, "PR checks for " + slug + ": reading from GitHub…")
        : h("p", { class: "note" }, "PR checks for " + slug + " not shown: " + (c.error || c.status || "no answer")),
    );
  }

  function jobsSource(data) {
    const cmd = data.command || {};
    if (data.source !== "live" && isLoading(cmd)) {
      return h(
        "p",
        { class: "banner" },
        "This list is this Mac's cache (job.json) while the live list is read from Linear " +
          "(F --read-only list --json); it fills in when the answer arrives.",
      );
    }
    if (data.source === "live") {
      return [
        h(
          "p",
          { class: "banner" },
          "Live from Linear (F --read-only list --json), read at most once a minute. " +
            "Title, age, Linear id and cache age come from this Mac's cache (job.json).",
        ),
        data.skipped
          ? h("p", { class: "note" }, data.skipped + " job(s) of F list not shown: an unexpected shape or a repeated job id")
          : null,
      ];
    }
    const why = cmd.error || (cmd.exit === 4 ? "Linear unreachable" : cmd.status || "no answer");
    return [
      h(
        "p",
        { class: "banner" },
        "This list is this Mac's cache: each job as this Mac last read it " +
          "from Linear (job.json). The live list could not be read.",
      ),
      h(
        "p",
        { class: "error" },
        "F --read-only list --json: " + why + exitText(cmd),
      ),
      stderrNote(cmd, "F --read-only list --json"),
    ];
  }

  // What a job needs, in the order the list shows it.
  const BUCKETS = [
    ["needs", "Needs you"],
    ["waiting", "Waiting"],
    ["flight", "In flight"],
    ["pr", "PR open"],
    ["done", "Done"],
  ];
  const DONE_PHASES = ["merged", "closed", "abandoned"];

  const OWNER_LABELS = {
    decision: "Owner decision",
    terminal: "Owner terminal required",
    captured: "Reply captured",
    processing: "Processing reply",
    checking: "Checking decision",
    held: "On hold",
    dependency: "Waiting on jobs",
  };

  function ownerStatus(r) {
    if (DONE_PHASES.includes(r.phase)) return null;
    // Only the helper can validate a reply. An older helper or the cache
    // can still identify a hold or a job waiting on another job.
    if (Object.hasOwn(r, "owner_status")) return r.owner_status;
    if (r.phase === "blocked" && (r.waits_on || []).length) return "dependency";
    return r.hold ? "held" : null;
  }

  function ownerNote(r) {
    const state = ownerStatus(r);
    if (!state) return null;
    return h("div", { class: "hold" }, OWNER_LABELS[state]);
  }

  // The board's columns use these buckets too, so a chip and a column
  // never disagree about where a job is.
  function bucketOf(r) {
    if (DONE_PHASES.includes(r.phase)) return "done";
    const state = ownerStatus(r);
    if (state === "decision" || state === "terminal") return "needs";
    if (state) return "waiting";
    if (r.phase === "escalated" || r.phase === "blocked") return "needs";
    if (r.phase === "pr-open" || r.phase === "pushed") return "pr";
    return "flight";
  }

  function listed(rows) {
    return (rows || []).filter((r) => r.group === "cached" || r.group === "live-only");
  }

  function needsYou(rows) {
    return listed(rows).filter((r) => bucketOf(r) === "needs").length;
  }

  function matches(r, query) {
    if (!query) return true;
    const hay = [r.id, r.repo, r.title, r.linear, r.pr ? "#" + r.pr : "", r.phase, r.home, r.kind, r.hold]
      .filter(Boolean)
      .join(" ")
      .toLowerCase();
    return hay.includes(query.toLowerCase());
  }

  // Sortable columns: [label, sort key]. Ages sort youngest first, the
  // rest ascending; a click on the sorted column turns it round.
  const JOB_COLUMNS = [
    ["Job", "id"],
    ["Phase", "phase"],
    ["Round", "round"],
    ["PR", "pr"],
    ["Home", "home"],
    ["Age", "age_s"],
    ["Linear", "linear"],
    ["Lease", "lease"],
    ["Cache age", "cache_age_s"],
  ];
  const DEFAULT_SORT = { key: "id", dir: "desc" };

  function sortValue(r, key) {
    if (key === "linear") {
      const m = /-([0-9]+)$/.exec(r.linear || "");
      return m ? Number(m[1]) : null;
    }
    if (key === "phase") return r.phase ? r.phase + " " + (r.kind || "") : null;
    if (key === "lease") return r.lease_state || (r.lease && r.lease.host) || null;
    const v = r[key];
    return v === undefined || v === "" ? null : v;
  }

  // Rows in the chosen order; empty values always last, ties by id,
  // newest first.
  function sortRows(rows, sort) {
    const { key, dir } = sort;
    const sign = dir === "desc" ? -1 : 1;
    const byId = (a, b) => (a.id < b.id ? 1 : a.id > b.id ? -1 : 0);
    return rows.slice().sort((a, b) => {
      const x = sortValue(a, key);
      const y = sortValue(b, key);
      if (x === null || y === null) return x === y ? byId(a, b) : x === null ? 1 : -1;
      const c = typeof x === "number" && typeof y === "number" ? x - y : String(x).localeCompare(String(y));
      return c ? sign * c : byId(a, b);
    });
  }

  function sortHeader(label, key, sort, actions) {
    const on = sort.key === key;
    const b = h(
      "button",
      { type: "button", class: "sort", title: "Sort by " + label.toLowerCase() },
      label,
      h("span", { class: "arrow", "aria-hidden": "true" }, on ? (sort.dir === "asc" ? " ▲" : " ▼") : ""),
    );
    if (actions && actions.sort) b.addEventListener("click", () => actions.sort(key));
    const th = h("th", { "aria-sort": on ? (sort.dir === "asc" ? "ascending" : "descending") : null }, b);
    return th;
  }

  function jobsTable(rows, isLive, multiRepo, sort, actions) {
    sort = sort || DEFAULT_SORT;
    const heads = JOB_COLUMNS.map(([label, key]) =>
      sortHeader(key === "lease" && !isLive ? "Lease (from cache)" : label, key, sort, actions),
    );
    const grid = table(
      heads,
      rows.map((r) => [
        jobCell(r, isLive, multiRepo),
        h(
          "div",
          null,
          badge(r.phase),
          r.phase === "escalated" && r.kind ? " " + r.kind : null,
          ownerNote(r),
          (r.waits_on || []).length
            ? h(
                "div",
                { class: "hold" },
                "waits on " + r.waits_on.map((w) => w.job + (w.kind ? " (" + w.kind + ")" : "")).join(", "),
              )
            : null,
        ),
        dash(r.round) + "/" + dash(r.max_rounds),
        prCell(r),
        dash(r.home),
        fmtAge(r.age_s),
        linearLink(r),
        leaseCell(r),
        fmtAge(r.cache_age_s),
      ]),
    );
    return h("div", { class: "jobs-table" }, grid);
  }

  // ------------------------------------------------------------- board --

  // Board columns follow the factory's phases (ACTIVE, PARKED, DONE in the
  // helper). A phase the helper adds later lands in "Other".
  const COLUMNS = [
    ["spec", "Spec", ["spec"]],
    ["build", "Build", ["build"]],
    ["review", "Review", ["review", "approve"]],
    ["pr", "PR open", ["pushed", "pr-open"]],
    ["needs", "Needs you", []],
    ["waiting", "Waiting", []],
    ["merged", "Merged", ["merged"]],
    ["closed", "Closed", ["closed", "abandoned"]],
  ];
  // Folded by default, like the finished group in the list.
  const FOLDED_COLUMNS = ["merged", "closed"];

  function columnOf(r) {
    const bucket = bucketOf(r);
    if (bucket === "needs" || bucket === "waiting") return bucket;
    const c = COLUMNS.find(([, , phases]) => phases.includes(r.phase));
    return c ? c[0] : "other";
  }

  function jobCard(r, isLive, multiRepo) {
    const onDisk = !(r.group === "live-only" && !r.on_disk);
    const title = r.title || (r.group === "live-only" ? "not on this Mac" : r.id);
    const meta = [multiRepo ? r.repo || "repo unknown" : null, r.linear ? String(r.linear) : null, r.home, r.age_s !== null && r.age_s !== undefined ? fmtAge(r.age_s) : null]
      .filter(Boolean)
      .join(" · ");
    const sessions = (r.sessions || []).filter((s) => typeof s.url === "string" && s.url.startsWith("https://"));
    return h(
      "article",
      { class: "card" + (bucketOf(r) === "needs" ? " card-alert" : "") + (onDisk ? " card-linked" : ""), "aria-label": title },
      // The whole card opens the job; the links inside sit above this one.
      onDisk ? h("a", { class: "card-link", href: "#/jobs/" + r.id, "aria-label": "Open " + title }) : null,
      h("div", { class: "card-meta" }, meta || "\u00a0"),
      // On a linked card the title and id are links of their own above the
      // card link: their text can be selected (draggable off), and a
      // modified, middle or right click acts as on any link.
      onDisk ? textLink("card-title", r.id, title, title) : h("div", { class: "card-title", title: title }, title),
      onDisk ? textLink("card-id mono", r.id, r.id) : h("div", { class: "card-id mono" }, r.id),
      ownerNote(r),
      h(
        "div",
        { class: "card-chips" },
        badge(r.phase),
        r.round ? h("span", { class: "badge v-muted" }, "round " + dash(r.round) + "/" + dash(r.max_rounds)) : null,
        r.phase === "escalated" && r.kind ? h("span", { class: "badge v-escalated" }, r.kind) : null,
        isLive && r.live === false ? h("span", { class: "badge v-muted" }, "cache only") : null,
        sessions.slice(0, 2).map((s) => h("span", { class: "chip-link" }, extLink(s.url, "Session " + s.short))),
      ),
      h(
        "div",
        { class: "card-foot" },
        r.pr ? h("span", { class: "card-pr" }, extLink(r.pr_url, "PR #" + r.pr), ciBadge(r)) : h("span", { class: "v-muted" }, "no PR"),
        r.linear ? linearLink(r) : null,
      ),
    );
  }

  // A card's title or id as a link to the job. A plain mouse click that
  // ends a text selection inside this link keeps the selection instead of
  // opening the job. Keyboard activation (detail 0) always opens it, and
  // a selection elsewhere on the page does not count.
  function textLink(cls, id, text, title) {
    const a = h("a", { class: cls, href: "#/jobs/" + id, draggable: "false", title: title || null }, text);
    a.addEventListener("click", (e) => {
      if (!e.detail || e.button || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
      const sel = root.getSelection ? root.getSelection() : null;
      if (sel && !sel.isCollapsed && sel.containsNode && sel.containsNode(a, true)) e.preventDefault();
    });
    return a;
  }

  // SVG needs its own namespace; h() makes HTML elements only.
  function svg(tag, attrs, ...kids) {
    const e = root.document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [k, v] of Object.entries(attrs || {})) e.setAttribute(k, String(v));
    for (const kid of kids) e.appendChild(kid);
    return e;
  }

  // A column's share of the board's cards, as a ring and its count.
  function countRing(count, total, label) {
    const c = 2 * Math.PI * 5;
    const ratio = total ? Math.min(count / total, 1) : 0;
    return h(
      "span",
      { class: "ring", title: count + " of " + total + " jobs on the board", "aria-label": count + " of " + total + " jobs in " + label },
      svg(
        "svg",
        { viewBox: "0 0 14 14", width: 14, height: 14, "aria-hidden": "true" },
        svg("circle", { cx: 7, cy: 7, r: 5, class: "ring-track" }),
        svg("circle", { cx: 7, cy: 7, r: 5, class: "ring-fill", "stroke-dasharray": c, "stroke-dashoffset": c * (1 - ratio) }),
      ),
      h("span", { "aria-hidden": "true" }, String(count)),
    );
  }

  function jobsBoard(rows, isLive, multiRepo, ui, actions) {
    const cols = {};
    for (const [k] of COLUMNS) cols[k] = [];
    cols.other = [];
    for (const r of rows) cols[columnOf(r)].push(r);
    const defs = COLUMNS.concat(cols.other.length ? [["other", "Other", []]] : []);
    // A column's fold is the user's last click on it, else its default:
    // open, or folded for Merged and Closed while a search is off and some
    // other column has cards (a Done or finished-phase filter leaves none,
    // and the board would show only strips). A search never refolds a
    // column the user opened. Empty columns stay folded.
    const foldState = ui.folds || {};
    const othersHaveCards = defs.some(([k]) => !FOLDED_COLUMNS.includes(k) && cols[k].length);
    return h(
      "div",
      { class: "board", role: "list", "aria-label": "Jobs by phase" },
      defs.map(([k, label]) => {
        const list = cols[k];
        const chosen = Object.hasOwn(foldState, k)
          ? foldState[k]
          : FOLDED_COLUMNS.includes(k) && !ui.query && othersHaveCards;
        const folded = !list.length || chosen;
        const head = h(
          "button",
          {
            type: "button",
            class: "col-head",
            "aria-expanded": folded ? "false" : "true",
            title: folded ? "Show " + label : "Fold " + label,
            // A folded strip shows its count only as a number the reader
            // skips, so the button names it.
            "aria-label": folded ? label + ", " + list.length + (list.length === 1 ? " job" : " jobs") : null,
            disabled: !list.length,
          },
          folded ? h("span", { class: "count", "aria-hidden": "true" }, String(list.length)) : h("span", { class: "phase-dot", "aria-hidden": "true" }),
          h("span", { class: "col-label" }, label),
          folded ? null : countRing(list.length, rows.length, label),
        );
        if (actions.fold && list.length) head.addEventListener("click", () => actions.fold(k, !folded));
        return h(
          "section",
          { class: "col" + (folded ? " col-folded" : ""), "data-phase": k, role: "listitem", "aria-label": folded && !list.length ? label + ", empty" : label },
          head,
          folded ? null : h("div", { class: "col-cards" }, list.map((r) => jobCard(r, isLive, multiRepo))),
        );
      }),
    );
  }

  function layoutToggle(ui, actions) {
    const btn = (key, label) => {
      const b = h("button", { type: "button", class: "chip", "aria-pressed": ui.layout === key ? "true" : "false" }, label);
      if (actions.layout) b.addEventListener("click", () => actions.layout(key));
      return b;
    };
    return h("div", { class: "layout", role: "group", "aria-label": "Layout" }, btn("list", "List"), btn("board", "Board"));
  }

  // A repo picker, only when the jobs span more than one repo.
  function repoPicker(ui, repoCounts, actions) {
    const keys = Object.keys(repoCounts).sort((a, b) => (a === UNKNOWN_REPO) - (b === UNKNOWN_REPO) || a.localeCompare(b));
    const total = keys.reduce((n, k) => n + repoCounts[k], 0);
    const opt = (value, label, n) =>
      h("option", { value: value, selected: ui.repo === value ? "selected" : null }, label + " (" + n + ")");
    const select = h(
      "select",
      { id: "job-repo", "aria-label": "Repo", title: "Show the jobs of one repo" },
      opt("all", "All repos", total),
      keys.map((k) => opt(k, k === UNKNOWN_REPO ? "repo unknown" : k, repoCounts[k])),
    );
    if (actions.repo) select.addEventListener("change", () => actions.repo(select.value));
    return select;
  }

  // A phase picker: the phases the listed jobs are in, with counts.
  function phasePicker(ui, phaseCounts, actions) {
    const keys = Object.keys(phaseCounts).sort();
    const total = keys.reduce((n, k) => n + phaseCounts[k], 0);
    const opt = (value, label, n) =>
      h("option", { value: value, selected: ui.phase === value ? "selected" : null }, label + " (" + n + ")");
    const select = h(
      "select",
      { id: "job-phase", "aria-label": "Phase", title: "Show the jobs in one phase" },
      opt("all", "All phases", total),
      keys.map((k) => opt(k, k, phaseCounts[k])),
    );
    if (actions.phase) select.addEventListener("change", () => actions.phase(select.value));
    return select;
  }

  function jobsFilterBar(ui, counts, total, actions, repoCounts, phaseCounts) {
    const chip = (key, label, n) => {
      const b = h(
        "button",
        { type: "button", class: "chip", "aria-pressed": ui.filter === key ? "true" : "false" },
        label,
        " ",
        h("span", { class: "count" }, String(n)),
      );
      if (actions.filter) b.addEventListener("click", () => actions.filter(key));
      return b;
    };
    const search = h("input", {
      type: "search",
      id: "job-search",
      value: ui.query,
      placeholder: "Search jobs (press /)",
      title: "Matches id, repo, title, Linear id, #PR, phase, home and hold",
      "aria-label": "Search jobs",
      autocomplete: "off",
      spellcheck: "false",
    });
    if (actions.query) {
      search.addEventListener("input", () => actions.query(search.value));
      search.addEventListener("keydown", (e) => {
        if (e.key === "Escape" && search.value) {
          e.preventDefault();
          actions.query("");
        }
      });
    }
    return h(
      "div",
      { class: "filters", role: "group", "aria-label": "Filter jobs" },
      layoutToggle(ui, actions),
      repoCounts ? repoPicker(ui, repoCounts, actions) : null,
      phaseCounts ? phasePicker(ui, phaseCounts, actions) : null,
      chip("all", "All", total),
      BUCKETS.map(([k, label]) => chip(k, label, counts[k])),
      search,
    );
  }

  function jobsView(data) {
    const rows = data.rows || [];
    const isLive = data.source === "live";
    const actions = data.actions || {};
    const ui = { filter: "all", query: "", repo: "all", phase: "all", sort: DEFAULT_SORT, doneOpen: false, layout: "list", folds: {}, ...(data.ui || {}) };
    const all = listed(rows);
    const noCache = rows.filter((r) => r.group === "no-cache");
    const unreadable = rows.filter((r) => r.group === "unreadable");
    const cmd = data.command || {};

    // Jobs per repo, before search, so the picker's counts stay put while
    // the user types. One known repo: no picker and no repo tags (jobs
    // with an unknown repo alone do not make a second one).
    const repoCounts = {};
    for (const r of all) repoCounts[repoKey(r)] = (repoCounts[repoKey(r)] || 0) + 1;
    const multiRepo = Object.keys(repoCounts).filter((k) => k !== UNKNOWN_REPO).length > 1;
    // A repo picked earlier that has no jobs now shows all.
    const repo = multiRepo && Object.hasOwn(repoCounts, ui.repo) ? ui.repo : "all";
    const inRepo = (r) => repo === "all" || repoKey(r) === repo;

    // Phases of the jobs in the picked repo, before search.
    const phaseCounts = {};
    for (const r of all) if (inRepo(r) && r.phase) phaseCounts[r.phase] = (phaseCounts[r.phase] || 0) + 1;
    const phase = Object.hasOwn(phaseCounts, ui.phase) ? ui.phase : "all";
    const sort = JOB_COLUMNS.some(([, k]) => k === (ui.sort || {}).key) ? ui.sort : DEFAULT_SORT;

    // Descending IDs put date-prefixed jobs in reverse date order.
    const found = sortRows(
      all.filter((r) => inRepo(r) && (phase === "all" || r.phase === phase) && matches(r, ui.query)),
      sort,
    );
    const groups = {};
    for (const [k] of BUCKETS) groups[k] = [];
    for (const r of found) groups[bucketOf(r)].push(r);
    const counts = {};
    for (const [k] of BUCKETS) counts[k] = groups[k].length;
    const visible = ui.filter === "all" ? found : groups[ui.filter] || [];

    let body;
    if (!all.length) {
      body = h("p", { class: "empty" }, "No jobs yet.");
    } else if (!visible.length) {
      const label = (BUCKETS.find(([k]) => k === ui.filter) || [])[1];
      const clear = h("button", { type: "button" }, "Clear filters");
      if (actions.clear) clear.addEventListener("click", actions.clear);
      const where = [
        label,
        repo !== "all" ? (repo === UNKNOWN_REPO ? "repo unknown" : repo) : null,
        phase !== "all" ? "phase " + phase : null,
      ].filter(Boolean);
      body = h(
        "p",
        { class: "empty" },
        "No jobs match" + (ui.query ? " “" + ui.query + "”" : "") + (where.length ? " in " + where.join(", ") : "") + ". ",
        clear,
      );
    } else if (ui.layout === "board") {
      body = jobsBoard(visible, isLive, multiRepo, ui, actions);
    } else if (ui.filter !== "all") {
      body = jobsTable(visible, isLive, multiRepo, sort, actions);
    } else {
      body = BUCKETS.filter(([k]) => groups[k].length).map(([k, label]) => {
        const heading = h("h2", null, label + " (" + groups[k].length + ")");
        if (k !== "done") return h("div", { class: "group" }, heading, jobsTable(groups[k], isLive, multiRepo, sort, actions));
        // Finished jobs stay folded unless asked for or searched.
        const d = h(
          "details",
          { class: "done", open: ui.doneOpen || Boolean(ui.query) },
          h("summary", null, heading),
          jobsTable(groups[k], isLive, multiRepo, sort, actions),
        );
        if (actions.doneOpen) d.addEventListener("toggle", () => actions.doneOpen(d.open));
        return d;
      });
    }

    return h(
      "section",
      null,
      h("h1", null, "Jobs"),
      jobsSource(data),
      h("div", { class: "toolbar" }, cmd.as_of ? asOf(cmd) : null, refreshButton(data.actions)),
      checksNote(data.checks_status),
      all.length ? jobsFilterBar({ ...ui, repo, phase }, counts, found.length, actions, multiRepo ? repoCounts : null, phaseCounts) : null,
      body,
      // GOO-828: each links to its job page, which shows both groups.
      noCache.length
        ? [
            h("h2", null, "Jobs not in cache"),
            h("ul", null, noCache.map((r) => h("li", null, jobLink(r.id)))),
          ]
        : null,
      unreadable.length
        ? [
            h("h2", null, "Unreadable job.json"),
            h("ul", null, unreadable.map((r) => h("li", null, jobLink(r.id), ": unreadable"))),
          ]
        : null,
    );
  }

  // GOO-828: a verify entry with no verdict is no run: the helper's skip
  // record or a disputed plan. Its reason, or null for a run.
  function noRun(v) {
    if (v.verdict) return null;
    if (typeof v.skipped === "string") return "skipped: " + v.skipped;
    if (typeof v.plan_disputed === "string") return "plan disputed: " + v.plan_disputed;
    return null;
  }

  function verifyLine(v, round) {
    if (!v) return null;
    const lead = "Round " + round + " verify (" + (v.field === "verify_shadow" ? "shadow" : v.field ? "gate" : "file only") + "): ";
    const none = noRun(v);
    if (none) return h("p", { class: "agent-text" }, lead, h("span", { class: "badge v-muted" }, none));
    return h(
      "p",
      { class: "agent-text" },
      lead,
      badge(v.verdict),
      " why: " + dash(v.why) + ", mode: " + dash(v.mode) + ", diff-finding: " + (v.diff_finding ? "yes " : "no"),
      v.diff_finding ? h("span", { class: "badge v-warn" }, "diff-finding") : null,
    );
  }

  // GOO-1028: agents write artifacts, and one could hold an owner command for
  // the owner to paste. No pattern finds every form, so nothing is matched or
  // hidden: text under .agent-text copies with "| " before each line, which
  // sh, bash and zsh refuse to run. A carriage return is Enter to a terminal
  // and an escape can end a bracketed paste, so control characters go too.
  function quoteAgentText(e) {
    const sel = root.getSelection && root.getSelection();
    const text = sel && sel.rangeCount ? sel.toString() : "";
    const to = e.type === "dragstart" ? e.dataTransfer : e.clipboardData;
    if (!text || !to) return;
    // Firefox can select several ranges, and toString() joins them all.
    const ranges = Array.from({ length: sel.rangeCount }, (_, i) => sel.getRangeAt(i));
    if (![...root.document.querySelectorAll(".agent-text")].some((n) => ranges.some((r) => r.intersectsNode(n)))) return;
    const lines = text.split(/\r\n|\r|\n/).map((x) => "| " + x.replace(/[\u0000-\u0008\u000b-\u001f\u007f-\u009f]/g, ""));
    if (e.type === "dragstart") to.clearData();
    else e.preventDefault();
    to.setData("text/plain", lines.join("\n"));
  }

  function artifactBlock(a, data, label) {
    const actions = data.actions || {};
    const open = (data.open || []).includes(a.key);
    const raw = (data.raw || []).includes(a.key);
    const loaded = (data.texts || {})[a.key];
    if (!a.present) {
      return h(
        "div",
        { class: "artifact" },
        h("strong", null, label),
        h("span", { class: "missing" }, " not written yet"),
      );
    }
    const toggle = h("button", { type: "button" }, raw ? "Show rendered" : "Show raw");
    if (actions.raw) toggle.addEventListener("click", () => actions.raw(a.key));
    let body = null;
    if (open) {
      body = loaded
        ? [
            h(
              "div",
              { class: "controls" },
              toggle,
              h("span", { class: "note" }, " Written by an agent, not by the owner. Copied text is quoted so that it does not run as a command."),
            ),
            h("div", { class: "agent-text" }, raw ? root.FactoryRender.raw(loaded.text) : root.FactoryRender.markdown(loaded.text)),
          ]
        : h("p", { class: "note" }, "loading");
    }
    const details = h("details", { class: "artifact", open: open }, h("summary", null, label), body);
    if (actions.open) {
      details.addEventListener("toggle", () => actions.open(a.key, details.open));
    }
    return details;
  }

  // The job's facts in one line: phase, repo, round, PR, Linear, home, ages.
  function jobFacts(r) {
    const items = [
      [badge(r.phase), r.phase === "escalated" && r.kind ? " " + r.kind : null],
      r.repo ? ["repo ", extLink(r.repo_url, r.repo)] : null,
      "round " + dash(r.round) + " of " + dash(r.max_rounds),
      r.pr ? ["PR ", prLink(r), r.checks ? [" ", ciBadge(r)] : null] : "no PR",
      r.linear ? linearLink(r) : null,
      r.home ? "home " + r.home : null,
      r.age_s !== null && r.age_s !== undefined ? "started " + fmtAge(r.age_s) + " ago" : null,
      r.cache_age_s !== null && r.cache_age_s !== undefined ? "cache " + fmtAge(r.cache_age_s) + " old" : null,
      r.sessions && r.sessions.length ? sessionLinks(r.sessions) : null,
    ].filter(Boolean);
    const out = [];
    items.forEach((x, i) => {
      if (i) out.push(h("span", { class: "sep", "aria-hidden": "true" }, "·"));
      out.push(h("span", null, x));
    });
    return [h("p", { class: "facts" }, out), r.hold ? h("p", { class: "hold agent-text" }, "hold: " + r.hold) : null];
  }

  // One row per lens, one column per round. A cell shows what job.json
  // recorded; the file's line 1 shows only where it differs.
  function roundsMatrix(rounds) {
    const lenses = [];
    for (const rd of rounds) for (const x of rd.reviews) if (!lenses.includes(x.lens)) lenses.push(x.lens);
    lenses.sort();
    const cell = (rd, lens) => {
      const x = rd.reviews.find((y) => y.lens === lens);
      if (!x) return "";
      if (x.mismatch) {
        return h(
          "span",
          { class: "cell" },
          badge(x.state),
          " ",
          h("span", { class: "badge v-warn" }, "mismatch"),
          h("span", { class: "note" }, " file: " + x.file),
        );
      }
      if (x.state) return badge(x.state);
      if (x.file) return h("span", { class: "cell" }, badge(x.file), h("span", { class: "note" }, " (file only)"));
      return "-";
    };
    return [
      lenses.length
        ? table(
            ["Lens", ...rounds.map((rd) => "Round " + rd.round)],
            lenses.map((lens) => [lens, ...rounds.map((rd) => cell(rd, lens))]),
          )
        : null,
      rounds.map((rd) => verifyLine(rd.verify, rd.round)),
    ];
  }

  function artifactGroups(artifacts, data) {
    const groups = [["Job files", []]];
    for (const a of artifacts) {
      const m = /^round-([0-9]+)\/(.+)$/.exec(a.key);
      const name = m ? "Round " + m[1] : "Job files";
      let g = groups.find(([n]) => n === name);
      if (!g) groups.push((g = [name, []]));
      g[1].push(artifactBlock(a, data, m ? m[2] : a.key));
    }
    return groups.filter(([, items]) => items.length).map(([name, items]) => h("div", { class: "group" }, h("h3", null, name), items));
  }

  // A plain-text brief of the job to paste into an agent session. It
  // describes only what the page shows; Linear text is quoted as data, and
  // it never names a command to run.
  function agentBrief(d) {
    const r = d.row || {};
    const q = (v) => JSON.stringify(String(v));
    const lines = ["Factory job " + d.id];
    if (r.title) lines.push("Title (from Linear): " + q(r.title));
    if (r.repo) lines.push("Repo profile: " + r.repo + (r.repo_url ? " " + r.repo_url : ""));
    if (r.group === "cached") {
      lines.push(
        "Phase: " + dash(r.phase) + (r.kind ? " (" + r.kind + ")" : "") +
          "; round " + dash(r.round) + " of " + dash(r.max_rounds) +
          (r.home ? "; home " + r.home : ""),
      );
      if (r.hold) lines.push("Hold (from Linear): " + q(r.hold));
      lines.push("PR: " + (r.pr ? "#" + r.pr + (r.pr_url ? " " + r.pr_url : "") : "none"));
      if (r.checks) {
        const failing = (r.checks.checks || []).filter((x) => x.state === "fail");
        lines.push("GitHub checks: " + (ciCounts(r.checks) || (r.checks.state === "unavailable" ? "unavailable" : "none")));
        for (const x of failing) {
          const why = whyText(x);
          lines.push(
            "  failing: " + (x.workflow ? x.workflow + " / " : "") + x.name +
              (why ? " — " + q(cut(why, 300)) : "") + (x.url ? " " + x.url : ""),
          );
        }
      }
      if (r.linear) lines.push("Linear: " + r.linear + (r.linear_url ? " " + r.linear_url : ""));
    } else if (r.group === "unreadable") {
      lines.push("job.json is unreadable on this Mac.");
    } else if (r.group === "no-cache") {
      lines.push("No job.json cache on this Mac.");
    }
    if ((d.rounds || []).length) {
      lines.push("", "Reviews (job.json verdict per lens):");
      for (const rd of d.rounds) {
        const parts = rd.reviews.map(
          (x) =>
            x.lens + " " + (x.state || (x.file ? x.file + " (file only)" : "-")) +
            (x.mismatch ? " (file says " + x.file + ": mismatch)" : ""),
        );
        lines.push("- Round " + rd.round + ": " + (parts.join(", ") || "no reviews"));
        const v = rd.verify;
        if (v) {
          lines.push(
            "- Round " + rd.round + " verify (" + (v.field === "verify_shadow" ? "shadow" : v.field ? "gate" : "file only") + "): " +
              dash(v.verdict) + ", why " + dash(v.why) + ", mode " + dash(v.mode) +
              ", diff-finding " + (v.diff_finding ? "yes" : "no"),
          );
        }
      }
    }
    const arts = d.artifacts || [];
    const present = arts.filter((a) => a.present).map((a) => a.key);
    const missing = arts.filter((a) => !a.present).map((a) => a.key);
    lines.push("", "Artifacts written: " + (present.join(", ") || "none"));
    if (missing.length) lines.push("Not written yet: " + missing.join(", "));
    lines.push("", "(Read-only snapshot from the factory UI at " + new Date().toISOString() + ".)");
    return lines.join("\n");
  }

  function copyForAgent(d) {
    const status = h("span", { class: "note", "aria-live": "polite" });
    const b = h("button", { type: "button", title: "Copies a plain-text brief of this job for an agent session" }, "Copy for agent");
    const wrap = h("div", { class: "controls copy" }, b, " ", status);
    b.addEventListener("click", () => {
      const text = agentBrief(d);
      const clip = root.navigator && root.navigator.clipboard;
      const fallback = () => {
        // No clipboard access: show the brief, selected, to copy by hand.
        status.textContent = "Copy blocked by the browser: the brief is selected below, press Cmd+C.";
        const box = h("textarea", { class: "brief", readonly: true, rows: 12, "aria-label": "Brief for an agent" }, text);
        const old = wrap.querySelector ? wrap.querySelector("textarea") : null;
        if (old) old.remove();
        wrap.appendChild(box);
        box.focus();
        box.select();
      };
      if (!clip || typeof clip.writeText !== "function") return fallback();
      clip.writeText(text).then(() => {
        status.textContent = "Copied.";
        root.setTimeout(() => {
          status.textContent = "";
        }, 2500);
      }, fallback);
    });
    return wrap;
  }

  function jobView(data) {
    const d = data.detail;
    const r = d.row || {};
    const actions = data.actions || {};
    const fields = h(
      "details",
      { class: "fold", open: Boolean(data.fieldsOpen) },
      h("summary", null, "job.json fields"),
      h("p", { class: "note" }, "Only the fields the UI lists are shown: never write_token, lease.session, full session ids or docs."),
      h("h3", null, "This Mac's fields"),
      keyValues(d.summary.local),
      h("h3", null, "Cache (cache_at " + fmtTime(d.summary.cache_at) + ")"),
      keyValues(d.summary.cache),
    );
    if (actions.fields) fields.addEventListener("toggle", () => actions.fields(fields.open));
    return h(
      "section",
      null,
      h("p", { class: "crumb" }, h("a", { href: jobsHash(state.jobsUi.layout) }, "← All jobs")),
      h("h1", null, d.id),
      r.title ? h("p", { class: "title lead" }, r.title) : null,
      r.group === "unreadable" ? h("p", { class: "error" }, "job.json is unreadable") : null,
      r.group === "no-cache" ? h("p", { class: "note" }, "not in cache") : null,
      r.group === "cached" ? jobFacts(r) : null,
      checksNote(d.checks_status),
      checksBlock(r),
      copyForAgent(d),
      h("h2", null, "Rounds"),
      d.rounds.length ? roundsMatrix(d.rounds) : h("p", { class: "note" }, "no rounds yet"),
      h("h2", null, "Artifacts"),
      artifactGroups(d.artifacts, data),
      fields,
    );
  }

  function flagsCell(row) {
    const out = [];
    // GOO-828: only a list; a number or an object would throw, a string
    // would show as its letters.
    for (const f of Array.isArray(row.flags) ? row.flags : []) out.push(f);
    if (row.flip) out.push("flip");
    if (row.overclaim) out.push("overclaim");
    if (row.revised) out.push("revised");
    return out.length ? out.join(", ") : "-";
  }

  function verifierView(data) {
    const bt = data.backtests || {};
    return h(
      "section",
      null,
      h("h1", null, "Verifier"),
      h(
        "p",
        null,
        "verify.mode: ",
        badge(data.mode.mode),
        data.mode.since ? " since " + data.mode.since : "",
      ),
      h("h2", null, "Backtests block"),
      h("p", { class: "note" }, "recomputed from this Mac's files (verify-backtest.jsonl), F stats key names"),
      table(
        ["Key", "Value"],
        Object.entries(bt).map(([k, v]) => [
          k,
          typeof v === "object" && v
            ? Object.entries(v).map(([a, b]) => a + " " + b).join(", ") || "-"
            : String(v),
        ]),
      ),
      h("h2", null, "Backtest rows"),
      data.skipped ? h("p", { class: "note" }, data.skipped + " malformed line(s) skipped") : null,
      data.truncated
        ? h("p", { class: "error" }, "verify-backtest.jsonl is over 2 MB: rows and counts cover its start only")
        : null,
      table(
        ["Job", "Verdict", "Why", "Flags", "Expect", "Match", "Owner verdict", "Owner note", "At", "Proof"],
        (data.rows || []).map((r) => [
          jobLink(r.job),
          badge(r.verdict),
          dash(r.why),
          flagsCell(r),
          dash(r.expect),
          compact(r.match),
          dash(r.owner_verdict),
          dash(r.owner_note),
          dash(r.at),
          dash(r.proof),
        ]),
      ),
      h("h2", null, "Verify runs per round"),
      (data.rounds || []).length
        ? table(
            ["Job", "Round", "Mode", "Verdict", "Why", "diff-finding"],
            data.rounds.map((r) => [
              h("a", { href: "#/jobs/" + r.job }, r.job),
              r.round + (r.respec ? " (before re-spec " + r.respec + ")" : ""),
              dash(r.mode) + (r.field === "verify_shadow" ? " (shadow)" : ""),
              noRun(r) ? h("span", { class: "badge v-muted" }, noRun(r)) : badge(r.verdict),
              dash(r.why),
              r.diff_finding ? "yes" : "no",
            ]),
          )
        : h("p", { class: "note" }, "no verify runs recorded"),
    );
  }

  function windowCells(w) {
    if (!w) return ["-", "-"];
    return [
      w.used_percentage === null || w.used_percentage === undefined ? "-" : w.used_percentage + "%",
      fmtTime(w.resets_at),
    ];
  }

  function budgetView(data) {
    const cmd = data.command || {};
    const a = data.answer;
    // Only the helper's own usage values sit beside its answer. A WAIT
    // answer carries none, and a newer reading could contradict the cached
    // answer, so current values appear only in the readings table.
    const windows = (a && a.usage) || {};
    return h(
      "section",
      null,
      h("h1", null, "Budget"),
      asOf(cmd),
      refreshButton(data.actions),
      commandStatus(cmd, "F --read-only budget"),
      a
        ? [
            h("p", { class: "go" }, h("span", { class: "badge " + (a.go ? "v-pass" : "v-changes") }, a.go ? "GO" : "WAIT")),
            h("p", null, "why: " + dash(a.why)),
            a.wake_at ? h("p", null, "wake at " + fmtTime(a.wake_at) + " (" + untilText(a.wake_at) + ")") : null,
            h("p", null, "reading: " + dash(a.reading) + (a.stale ? " (stale)" : "")),
            a.limits_error ? h("p", { class: "error" }, a.limits_error) : null,
          ]
        : null,
      h(
        "p",
        { class: "note" },
        data.session
          ? "Answer for session " + data.session + ": the session with the newest usage reading on this Mac " +
              "when the answer was made. That can be any Claude Code session here, not necessarily the factory loop's."
          : "No usage reading on this Mac: F budget ran with no session id.",
      ),
      data.limits
        ? table(
            ["Window", "Used", "Resets", "Default limit"],
            Object.keys(data.limits).map((w) => [w, ...windowCells(windows[w]), data.limits[w] + "%"]),
          )
        : null,
      data.constants_error
        ? h("p", { class: "error" }, "Default limits or readings not shown: " + data.constants_error)
        : null,
      h("h2", null, readingsTitle(data.usage_trust_s)),
      readingsTable(data),
    );
  }

  // The windows, limits and reading ages are the helper's (F --read-only
  // constants); the server sends them with the answer.
  function readingsTitle(trust) {
    if (!trust) return "Readings";
    const n = trust % 3600 === 0 ? trust / 3600 : Math.round(trust / 60);
    const unit = trust % 3600 === 0 ? "hour" : "minute";
    return "Readings of the last " + n + " " + unit + (n === 1 ? "" : "s");
  }

  function readingsTable(data) {
    if (!Array.isArray(data.readings)) return null;
    if (!data.readings.length) return h("p", { class: "note" }, "no readings");
    const wins = Object.keys(data.limits || {});
    return table(
      ["Session", "Seen", ...wins.flatMap((w) => [w, w + " resets"])],
      data.readings.map((r) => [
        r.session === data.session ? r.session + " (used for the answer)" : r.session,
        fmtTime(r.seen_at) + (r.stale ? " (stale)" : ""),
        ...wins.flatMap((w) => windowCells((r.windows || {})[w])),
      ]),
    );
  }

  function listOrNone(items) {
    return items && items.length
      ? h("ul", null, items.map((x) => h("li", null, compact(x))))
      : h("p", { class: "note" }, "none");
  }

  function healthView(data) {
    const cmd = data.command || {};
    const d = data.doctor || {};
    const v = d.verify || {};
    return h(
      "section",
      null,
      h("h1", null, "Health"),
      asOf(cmd),
      refreshButton(data.actions),
      commandStatus(cmd, "F --read-only doctor"),
      h("h2", null, "Problems"),
      isLoading(cmd)
        ? h("p", { class: "note" }, "not known yet: F doctor has not answered")
        : listOrNone(data.problems),
      data.doctor
        ? [
            h("h2", null, "Doctor"),
            table(
              ["Field", "Value"],
              [
                ["host", dash(d.host)],
                ["key file", dash(d.key_file)],
                ["key", dash(d.key)],
                ["Linear", dash(d.linear)],
                ["jobs in Linear", dash(d.jobs_in_linear)],
                ["verify mode", dash(v.mode) + (v.since ? " since " + v.since : "")],
                ["inbound blocked", compact(v.inbound_blocked)],
              ],
            ),
            h("h2", null, "Tools"),
            keyValues(v.tools),
            h("h2", null, "Leftovers"),
            keyValues(v.leftovers),
            h("h2", null, "Residuals"),
            keyValues(v.residuals),
          ]
        : null,
    );
  }

  function parallelView(data) {
    const mode = data.mode || {};
    return h(
      "section",
      null,
      h("h1", null, "Parallel jobs"),
      data.state === "dormant"
        ? h("p", { class: "banner" }, "Parallel jobs: off (no mode file on this Mac)")
        : h(
            "p",
            null,
            "mode: ",
            badge(mode.mode),
            mode.slots ? ", slots " + mode.slots : "",
            mode.since ? ", since " + mode.since : "",
          ),
      ["Slots", "Claims", "Waiting jobs"].map((t) =>
        h("div", { class: "panel" }, h("h2", null, t), h("p", { class: "note" }, "nothing to show yet")),
      ),
      data.state === "lit"
        ? [
            h("h2", null, "Log (last 200 rows)"),
            data.skipped ? h("p", { class: "note" }, data.skipped + " malformed line(s) skipped") : null,
            table(
              ["At", "Host", "Mode", "Kind", "Job", "Other"],
              data.rows.map((r) => [
                dash(r.at),
                dash(r.host),
                dash(r.mode),
                dash(r.kind),
                dash(r.job),
                Object.keys(r.extra || {}).length ? h("span", { class: "mono" }, JSON.stringify(r.extra)) : "",
              ]),
            ),
          ]
        : null,
    );
  }

  const views = {
    jobs: jobsView,
    job: jobView,
    verifier: verifierView,
    budget: budgetView,
    health: healthView,
    parallel: parallelView,
  };

  // -------------------------------------------------------------- app --

  const NAV = [
    ["jobs", "Jobs"],
    ["verifier", "Verifier"],
    ["budget", "Budget"],
    ["health", "Health"],
    ["parallel", "Parallel"],
  ];
  // The Jobs layout lives in the hash (#/jobs?layout=board), so a link or
  // a reload keeps it. List is the default and adds nothing.
  function jobsHash(layout) {
    return layout === "board" ? "#/jobs?layout=board" : "#/jobs";
  }

  const state = {
    route: null,
    job: null,
    seq: 0,
    jobs: null, // the last /api/jobs answer, redrawn on filter and search
    jobsUi: { filter: "all", query: "", repo: "all", phase: "all", sort: { key: "id", dir: "desc" }, doneOpen: false, layout: "list", folds: {} },
    fieldsOpen: false,
  };

  function titleFor(route, data) {
    if (!route) return "Factory";
    if (route.view === "job") return route.id + " · Factory";
    if (route.view === "jobs") {
      const n = needsYou((data && data.rows) || []);
      return "Jobs" + (n ? " (" + n + (n === 1 ? " needs" : " need") + " you)" : "") + " · Factory";
    }
    const nav = NAV.find(([k]) => k === route.view);
    return (nav ? nav[1] : route.view) + " · Factory";
  }

  function setTitle(data) {
    root.document.title = titleFor(state.route, data);
  }

  function parseRoute(hash) {
    if (hash === "#/jobs?layout=board") return { view: "jobs", layout: "board" };
    const m = /^#\/(jobs|verifier|budget|health|parallel)(?:\/([^/]+))?$/.exec(hash || "");
    if (!m) return null;
    if (m[2] && (m[1] !== "jobs" || !JOB_ID.test(m[2]))) return null;
    return m[2] ? { view: "job", id: m[2] } : { view: m[1] };
  }

  // The server names its code in X-Factory-UI-Version. The first version
  // seen is the page's; a different one means the server restarted on new
  // code (run.sh --reload), so the page reloads to load it.
  let uiVersion = null;
  function noteVersion(v) {
    if (!v) return false;
    if (uiVersion === null) {
      uiVersion = v;
      return false;
    }
    return v !== uiVersion;
  }

  function getJSON(url) {
    return fetch(url, { cache: "no-store", credentials: "same-origin" }).then((res) => {
      if (noteVersion(res.headers ? res.headers.get("X-Factory-UI-Version") : null)) {
        root.location.reload();
        return new Promise(() => {}); // the page is going away
      }
      return res.json().then((body) => ({ ok: res.ok, status: res.status, body }));
    });
  }

  // A redraw keeps the focused field (by id) and its caret, so a refresh
  // never steals the search box from the user.
  function mount(node) {
    const doc = root.document;
    const active = doc.activeElement;
    const keep = active && active.id ? { id: active.id, start: active.selectionStart, end: active.selectionEnd } : null;
    doc.getElementById("app").replaceChildren(node);
    if (!keep) return;
    const again = doc.getElementById(keep.id);
    if (!again || typeof again.focus !== "function") return;
    again.focus();
    if (typeof keep.start === "number" && typeof again.setSelectionRange === "function") {
      again.setSelectionRange(keep.start, keep.end);
    }
  }

  function showError(message) {
    mount(h("p", { class: "error" }, message));
  }

  function renderNav() {
    const current = state.route ? (state.route.view === "job" ? "jobs" : state.route.view) : "";
    root.document.getElementById("nav").replaceChildren(
      ...NAV.map(([k, label]) =>
        h("a", { href: k === "jobs" ? jobsHash(state.jobsUi.layout) : "#/" + k, class: k === current ? "active" : null }, label),
      ),
    );
  }

  function jobsActions() {
    const ui = state.jobsUi;
    return {
      refresh: () => load(true),
      filter(key) {
        ui.filter = ui.filter === key && key !== "all" ? "all" : key;
        drawJobs();
      },
      query(q) {
        ui.query = q;
        drawJobs();
      },
      repo(key) {
        ui.repo = key;
        drawJobs();
      },
      phase(key) {
        ui.phase = key;
        drawJobs();
      },
      sort(key) {
        const s = ui.sort || {};
        // Ids and ages read newest first on the first click.
        const first = key === "id" ? "desc" : "asc";
        ui.sort = { key, dir: s.key === key ? (s.dir === "asc" ? "desc" : "asc") : first };
        drawJobs();
      },
      clear() {
        ui.filter = "all";
        ui.query = "";
        ui.repo = "all";
        ui.phase = "all";
        drawJobs();
      },
      doneOpen(open) {
        ui.doneOpen = open;
      },
      layout(v) {
        // hashchange redraws; onHash skips the reload for a layout change.
        root.location.hash = jobsHash(v);
      },
      fold(k, folded) {
        ui.folds = { ...ui.folds, [k]: folded };
        drawJobs();
      },
    };
  }

  function drawJobs() {
    if (!state.jobs || !state.route || state.route.view !== "jobs") return;
    // A redraw (refresh, filter, fold) replaces the board; keep its scroll.
    const doc = root.document;
    const old = doc.querySelector ? doc.querySelector(".board") : null;
    const scroll = old ? [old.scrollLeft, old.scrollTop] : null;
    mount(views.jobs({ ...state.jobs, ui: { ...state.jobsUi }, actions: jobsActions() }));
    const board = doc.querySelector ? doc.querySelector(".board") : null;
    // Fit first: restoring the scroll into the taller fallback height would
    // clamp it, and the board would jump up on every refresh.
    fitBoard(board);
    if (board && scroll) {
      board.scrollLeft = scroll[0];
      board.scrollTop = scroll[1];
    }
    setTitle(state.jobs);
  }

  // The board fills the window below whatever sits above it (a banner, a
  // wrapped toolbar), so the page itself does not scroll as well.
  function fitBoard(board) {
    if (!board || !board.getBoundingClientRect) return;
    const top = board.getBoundingClientRect().top + (root.scrollY || 0);
    board.style.setProperty("--board-top", Math.round(top) + "px");
  }
  if (root.addEventListener) {
    root.addEventListener("resize", () => fitBoard(root.document.querySelector(".board")));
  }

  function jobActions() {
    return {
      fields(open) {
        state.fieldsOpen = open;
      },
      open(key, isOpen) {
        const ui = state.job;
        if (!ui || ui.open.has(key) === isOpen) return;
        if (isOpen) {
          ui.open.add(key);
          loadArtifact(key);
        } else {
          ui.open.delete(key);
        }
      },
      raw(key) {
        const ui = state.job;
        if (ui.raw.has(key)) ui.raw.delete(key);
        else ui.raw.add(key);
        drawJob();
      },
    };
  }

  function onJobPage(ui) {
    const r = state.route;
    return Boolean(ui && r && r.view === "job" && r.id === ui.id);
  }

  function drawJob() {
    const ui = state.job;
    // A late response must not replace another view the user moved to.
    if (!ui || !ui.detail || !onJobPage(ui)) return;
    mount(
      views.job({
        detail: ui.detail,
        texts: ui.texts,
        open: [...ui.open],
        raw: [...ui.raw],
        fieldsOpen: state.fieldsOpen,
        actions: jobActions(),
      }),
    );
    setTitle(null);
  }

  function loadArtifact(key) {
    const ui = state.job;
    return getJSON("/api/jobs/" + ui.id + "/artifact/" + key)
      .then((res) => (res.ok ? res.body : { text: "not written yet", truncated: false }))
      .catch(() => ({ text: "could not reach the server", truncated: false }))
      .then((text) => {
        if (state.job !== ui || !onJobPage(ui)) return;
        ui.texts[key] = text;
        drawJob();
      });
  }

  // A command the server is still running (a first read, or a refresh
  // longer than the request's wait): ask again soon for its answer. The
  // retry is dropped once any other load has started.
  function pending(data) {
    const cmds = [data && data.command, ...Object.values((data && data.checks_status) || {})];
    return cmds.some((c) => c && (isLoading(c) || c.running));
  }

  function retryIfPending(data, seq) {
    if (!pending(data)) return;
    root.setTimeout(() => (seq === state.seq ? load(false) : null), PENDING_RETRY_MS);
  }

  function load(refresh) {
    const route = state.route;
    const seq = ++state.seq;
    if (!route) return Promise.resolve();
    if (route.view === "job") {
      if (!state.job || state.job.id !== route.id) {
        state.job = { id: route.id, open: new Set(), raw: new Set(), texts: {}, detail: null };
      }
      const ui = state.job;
      return getJSON("/api/jobs/" + route.id)
        .then((res) => {
          if (seq !== state.seq) return;
          if (!res.ok) return showError("no such job: " + route.id);
          ui.detail = res.body;
          drawJob();
          retryIfPending(res.body, seq);
          return Promise.all([...ui.open].map(loadArtifact));
        })
        .catch(() => {
          // A failure of a request the user has moved on from stays quiet.
          if (seq === state.seq) showError("could not reach the server");
        });
    }
    const url = "/api/" + route.view + (refresh ? "?refresh=1" : "");
    return getJSON(url)
      .then((res) => {
        if (seq !== state.seq) return;
        if (!res.ok) return showError("error " + res.status);
        const data = res.body;
        const view = Object.hasOwn(views, route.view) ? views[route.view] : null;
        if (typeof view !== "function") return showError("not found");
        retryIfPending(data, seq);
        if (route.view === "jobs") {
          state.jobs = data;
          return drawJobs();
        }
        data.actions = { refresh: () => load(true) };
        mount(view(data));
        setTitle(data);
      })
      .catch(() => {
        if (seq === state.seq) showError("could not reach the server");
      });
  }

  function onHash() {
    const route = parseRoute(root.location.hash);
    if (!route) {
      // An in-page anchor from a rendered file keeps the current view.
      if (state.route) return;
      root.location.hash = "#/jobs";
      return;
    }
    const moved = !state.route || state.route.view !== route.view || state.route.id !== route.id;
    state.route = route;
    if (route.view === "jobs") {
      const layout = route.layout || "list";
      if (!moved && state.jobsUi.layout !== layout) {
        // Only the layout changed: redraw what is loaded, no new read.
        state.jobsUi.layout = layout;
        renderNav();
        drawJobs();
        return;
      }
      state.jobsUi.layout = layout;
    }
    renderNav();
    if (moved) {
      // Back on Jobs: show the last list at once while it reloads.
      if (route.view === "jobs" && state.jobs) drawJobs();
      else {
        mount(h("p", { class: "note loading" }, "Loading…"));
        setTitle(null);
      }
    }
    load(false);
  }

  function start() {
    root.addEventListener("hashchange", onHash);
    root.document.addEventListener("copy", quoteAgentText);
    root.document.addEventListener("dragstart", quoteAgentText);
    // "/" jumps to the job search, as in most list tools.
    root.document.addEventListener("keydown", (e) => {
      if (e.key !== "/" || e.metaKey || e.ctrlKey || e.altKey) return;
      const t = e.target;
      if (t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.isContentEditable)) return;
      const box = root.document.getElementById("job-search");
      if (!box) return;
      e.preventDefault();
      box.focus();
      box.select();
    });
    onHash();
    root.setInterval(() => {
      if (root.document.visibilityState !== "visible" || !state.route) return;
      if (FILE_VIEWS.includes(state.route.view)) load(false);
    }, FILE_REFRESH_MS);
  }

  root.FactoryUI = { views, fmtAge, parseRoute, noteVersion, titleFor, agentBrief, _state: state, _drawJob: drawJob, _load: load, _quoteAgentText: quoteAgentText };
  if (root.location && root.document.readyState) {
    if (root.document.readyState === "loading") {
      root.document.addEventListener("DOMContentLoaded", start);
    } else {
      start();
    }
  }
})(typeof window !== "undefined" ? window : globalThis);
