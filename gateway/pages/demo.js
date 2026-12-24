/* The /demo page, one script for both languages. Every word comes from strings.json (window.CB_STRINGS) or from the
   server's answer (view[lang]); data goes in as text, never as HTML. */
(function () {
  "use strict";
  var lang = new URLSearchParams(location.search).get("lang") === "zh" ? "zh" : "en";
  var S = window.CB_STRINGS[lang], T = S.page;
  var local = ["127.0.0.1", "localhost", "[::1]"].indexOf(location.hostname) >= 0;
  var RUN = "cbLinkRun";

  function fill(text, words) {
    return String(text).replace(/\{(\w+)\}/g, function (all, name) {
      return words && words[name] !== undefined ? words[name] : all;
    });
  }
  function t(key, words) { return fill(T[key] === undefined ? key : T[key], words); }
  function id(name) { return document.getElementById(name); }
  function el(tag, attrs, children) {
    var n = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) {
      if (k === "text") { n.textContent = attrs[k]; } else if (k === "cls") { n.className = attrs[k]; } else { n.setAttribute(k, attrs[k]); }
    });
    (children || []).forEach(function (c) { if (c) { n.appendChild(typeof c === "string" ? document.createTextNode(c) : c); } });
    return n;
  }

  // the words of the page
  document.documentElement.lang = lang === "zh" ? "zh-CN" : "en";
  document.title = T.title;
  document.querySelectorAll("[data-t]").forEach(function (n) { n.textContent = t(n.getAttribute("data-t"), window.CB_LIMITS); });
  id("language").textContent = T.language;
  id("language").href = T.languageHref;
  id("language").lang = lang === "zh" ? "en" : "zh-CN";

  function stored(key, value, box) {
    try {
      box = box || sessionStorage;
      if (value === undefined) { return box.getItem(key); }
      if (value === null) { box.removeItem(key); } else { box.setItem(key, value); }
    } catch (e) { /* private window: one session per load */ }
    return null;
  }
  function mark() { return Math.random().toString(16).slice(2, 10); }
  /* On a person's own computer the runs stay one series after the tab is closed: the changed list comes days later. On a
     shared server a tab keeps to itself. */
  var lasting = local ? window.localStorage : undefined;
  var session = stored("cbLinkSession", undefined, lasting);
  if (!session) { session = "web-" + mark(); stored("cbLinkSession", session, lasting); }

  function list(items) { return el("ul", { cls: "tight" }, items.map(function (x) { return el("li", { text: x }); })); }

  function box(tone, title, items) {
    return items && items.length ? el("div", { cls: "box " + tone }, [el("strong", { text: title }), list(items)]) : null;
  }

  function long(text, limit) {
    if (text.length <= limit) { return el("span", { text: text }); }
    var cut = text.lastIndexOf(" ", limit);
    cut = cut < limit / 2 ? limit : cut;
    return el("span", {}, [text.slice(0, cut) + " ... ", el("details", {}, [el("summary", { text: t("showAll") }), el("span", { text: text })])]);
  }

  function table(view) {
    var heads = ["colNo", "colClause", "colCheck", "colStatus", "colText", "colFigure", "colOwner"].map(function (k) { return t(k); });
    var body = el("tbody");
    view.statements.forEach(function (s) {
      function cell(i, cls, children) { return el("td", { cls: cls, "data-head": heads[i] }, children); }
      body.appendChild(el("tr", s.stale ? { cls: "stale" } : {}, [
        cell(0, "short", [el("strong", { text: s.id })]),
        cell(1, "c-clause short", [s.clause]),
        cell(2, "c-check short", [s.title]),
        cell(3, "short", [el("span", { cls: "badge " + s.status, text: s.status_label }), s.stale ? " " : null,
                     s.stale ? el("span", { cls: "badge again", text: t("stale") }) : null]),
        cell(4, "c-text", [
          s.reply ? el("p", { cls: "reply", text: s.reply }) : null,
          el(s.reply ? "div" : "span", s.reply ? { cls: "muted small" } : {}, [long(s.text, s.reply ? 260 : 420)]),
          s.text_en ? el("details", {}, [el("summary", { text: t("showEnglish") }), el("p", { text: s.text_en, lang: "en" })]) : null,
          s.quote ? el("details", {}, [el("summary", { text: t("showQuote") }), el("p", { text: s.quote })]) : null]),
        cell(5, "c-figure", s.figure ? [long(s.figure, 160)] : []),
        cell(6, "c-owner", [s.owner])
      ]));
    });
    return el("div", { cls: "table-wrap" }, [el("table", {}, [
      el("thead", {}, [el("tr", {}, heads.map(function (h) { return el("th", { scope: "col", text: h }); }))]), body])]);
  }

  function legend() {
    return el("details", {}, [el("summary", { text: t("legendTitle") }), el("ul", { cls: "legend" },
      [["covered", "legendCovered"], ["partial", "legendPartial"], ["gap", "legendGap"], ["human_required", "legendHuman"], ["stale", "legendStale"]].map(function (p) {
        return el("li", {}, [el("span", { cls: "badge " + (p[0] === "stale" ? "again" : p[0]), text: t(p[0]) }), " " + t(p[1])]);
      }))]);
  }

  function technical(run) {
    var hashes = [["tender", S.which.tender], ["panel_list", S.which.panel_list], ["plan", "pack-plan.json"]].map(function (pair) {
      var item = (run.inputs || {})[pair[0]] || {};
      var same = !item.uploaded_as || !item.sha256 ? "" : " (" + t(item.uploaded_as === item.sha256 ? "techSame" : "techDiffers") + ")";
      return el("li", {}, [pair[1] + ": ", el("code", { text: item.sha256 || t("none") }), same]);
    });
    var files = (run.files || []).filter(function (f) { return !/\.docx$/.test(f.name); }).map(function (f) {
      return el("li", {}, [el("a", { href: f.url, target: "_blank", rel: "noopener", text: f.name }), " · " + (S.files[f.name] || "")]);
    });
    return el("details", {}, [
      el("summary", { text: t("technical") }),
      el("p", { cls: "muted", text: t("techJob", { job: run.job_id, ms: run.duration_ms, blocked: run.submit_blocked, confirmed: run.confirmed_by_person }) }),
      el("h4", { text: t("techFiles") }), el("ul", { cls: "tight" }, files),
      el("h4", { text: t("techHashes") }), el("ul", { cls: "tight" }, hashes),
      el("details", {}, [el("summary", { text: t("techReply") }), el("p", { text: run.reply || "", lang: "en" })])
    ]);
  }

  function result(title, run) {
    var v = run.view[lang], read = v.reading, ch = v.changes;
    var words = (run.files || []).filter(function (f) { return /\.docx$/.test(f.name); });
    // what changed stands right under the result: that is why somebody uploads a second list. "There is no earlier run" can wait
    var changes = el("div", { cls: "box " + ch.tone }, [ch.title ? el("strong", { text: ch.title }) : null].concat(
      ch.lines.map(function (x) { return el("p", { text: x }); })));
    words.sort(function (a, b) { return (/\.zh\./.test(b.name) === (lang === "zh")) - (/\.zh\./.test(a.name) === (lang === "zh")); });
    return el("section", { cls: "card" }, [
      el("h3", { text: title }),
      el("p", { cls: "headline " + v.headline.tone, text: v.headline.text }),
      el("p", { text: v.headline.next }),
      ch.title ? changes : null,
      box("basis", t("basisTitle"), v.basis),
      el("h4", { text: t("readTitle") }),
      el("p", { cls: "hint", text: t("readHint") }),
      el("dl", { cls: "facts" }, read.facts.map(function (f) { return el("div", {}, [el("dt", { text: f[0] }), el("dd", { text: f[1] })]); })),
      box("basis", t("sampleTitle"), read.sample),
      box("stop", t("problemsTitle"), read.problems),
      box(read.rows_missing ? "warn" : "basis", t("notUsedTitle"), read.rows_not_used),
      box(read.to_check ? "warn" : "basis", t("assumedTitle"), read.assumptions),
      ch.title ? null : changes,
      el("h4", { text: t("wordTitle") }),
      el("p", { cls: "hint", text: t("wordHint") }),
      el("p", {}, words.map(function (f, i) {
        return el("a", { cls: "button" + (i ? " second" : ""), href: f.url, download: f.name, text: S.files[f.name] || f.name, style: "margin:0 8px 8px 0" });
      })),
      el("h4", { text: t("tableTitle") })
    ].concat(v.notes.map(function (n) { return el("p", { cls: "note", text: n }); }),
      [box("warn", t("unusedTitle"), v.unused), table(v), legend(), technical(run)]));
  }

  function failure(out, status, body) {
    if (status === 401) { id("auth").hidden = false; return; }
    var message = body && body.message, words = {};
    Object.keys(message && message.words || {}).forEach(function (k) { words[k] = message.words[k]; });
    if (words.which) { words.which = S.which[words.which] || words.which; }
    var text = message && S.errors[message.text] ? fill(S.errors[message.text], words) : t("unknownError");
    out.appendChild(el("div", { cls: "err", role: "alert", text: text }));
  }

  function status(ref) {
    return fetch("/api/tender/link/status/" + session + "?ref=" + encodeURIComponent(ref || "")).then(function (r) { return r.ok ? r.json() : {}; });
  }
  function names(r) { return r.tender + " + " + r.panel_list; }

  /* Seconds while it runs; for an upload also "waiting for the previous run", asked every other second. */
  function clock(statusEl, ref) {
    var t0 = Date.now(), before = null, ticks = 0;
    function show() {
      var s = Math.floor((Date.now() - t0) / 1000);
      statusEl.textContent = before ? t("waiting", { files: names(before), s: s }) : t("running", { s: s });
      if (ref && ++ticks % 2 === 0) {
        status(ref).then(function (st) {
          var waits = (st.waiting || []).some(function (r) { return r.ref === ref; });
          before = waits && (st.running || [])[0] || null;
        }).catch(function () { /* the upload itself reports a closed window */ });
      }
    }
    show();
    var timer = setInterval(show, 1000);
    return { stop: function () { clearInterval(timer); return ((Date.now() - t0) / 1000).toFixed(1); } };
  }

  function call(url, options, out, statusEl, button, ref, render) {
    out.textContent = "";
    button.disabled = true;
    var ticking = clock(statusEl, ref);
    fetch(url, options).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (body) { return { status: r.status, body: body }; });
    }).then(function (res) {
      var s = ticking.stop();
      statusEl.textContent = "";
      if (res.status !== 200 || !res.body.ok) { failure(out, res.status, res.body); return; }
      statusEl.textContent = t("done", { s: s });
      render(res.body);
    }, function () {
      ticking.stop();
      statusEl.textContent = "";
      out.appendChild(el("div", { cls: "err", role: "alert", text: t(local ? "closedLocal" : "closedRemote") }));
    }).catch(function (e) {
      out.appendChild(el("div", { cls: "err", role: "alert", text: t("unknownError") }));
      if (window.console) { console.error(e); }
    }).then(function () { button.disabled = false; });
  }

  id("runDemo").addEventListener("click", function () {
    var out = id("demoOut");
    call("/api/tender/link/demo", { method: "POST" }, out, id("demoStatus"), this, "", function (body) {
      out.appendChild(result(t("demoA"), body.rev_a));
      out.appendChild(result(t("demoB"), body.rev_b));
    });
  });

  function showUpload(body) {
    id("uploadOut").appendChild(result(t("yourFiles", { files: body.inputs.tender.original_name + " + " + body.inputs.panel_list.original_name }), body));
  }

  id("upload").addEventListener("submit", function (ev) {
    ev.preventDefault();
    var out = id("uploadOut"), tender = id("tender").files[0], panel = id("panel_list").files[0], number = id("panels_per_stillage");
    out.textContent = "";
    if (!tender || !panel) { out.appendChild(el("div", { cls: "err", role: "alert", text: t("chooseFiles") })); return; }
    var form = new FormData(this), ref = mark() + mark();
    // a number field gives "" for "abc": the browser knows it was not empty
    if (number.validity.badInput) { form.set("panels_per_stillage", "?"); }
    form.append("session_id", session);
    form.append("run_ref", ref);
    stored(RUN, JSON.stringify({ ref: ref, tender: tender.name, panel_list: panel.name }));
    call("/api/tender/link", { method: "POST", body: form }, out, id("uploadStatus"), id("uploadBtn"), ref, showUpload);
  });

  /* After a reload: a run that was going is still going, or has ended since. */
  (function resume() {
    var run = null;
    try { run = JSON.parse(stored(RUN) || "null"); } catch (e) { run = null; }
    if (!run || !run.ref) { return; }
    var statusEl = id("uploadStatus"), button = id("uploadBtn"), out = id("uploadOut");
    function end() { statusEl.textContent = ""; button.disabled = false; stored(RUN, null); }
    function ask() {
      status(run.ref).then(function (st) {
        if (st.finished) {
          button.disabled = false;
          // a result stays on the page after a reload or in the other language, until the next run
          if (st.finished.status === 200) { statusEl.textContent = t("finishedAway"); showUpload(st.finished.body); } else { end(); failure(out, st.finished.status, st.finished.body); }
          return;
        }
        var mine = (st.running || []).concat(st.waiting || []).filter(function (r) { return r.ref === run.ref; })[0];
        if (!mine) { end(); return; }
        button.disabled = true;
        statusEl.textContent = t("stillGoing", { files: names(mine), s: Math.floor(mine.seconds) });
        setTimeout(ask, 1000);
      }).catch(function () {
        end();
        out.appendChild(el("div", { cls: "err", role: "alert", text: t(local ? "closedLocal" : "closedRemote") }));
      });
    }
    ask();
  }());
}());
