/* Subsequence: small progressive enhancements. Every page is readable without this file. */
(function () {
  "use strict";
  var doc = document.documentElement;
  doc.classList.remove("nojs");
  doc.classList.add("js");

  function $(sel, root) { return (root || document).querySelector(sel); }
  function $$(sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); }
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  var MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  function fmtDate(d) {
    if (!d) return "";
    var p = d.slice(0, 10).split("-");
    return MONTHS[+p[1] - 1] + " " + (+p[2]) + ", " + p[0];
  }
  var ARROW = '<svg class="arr" width="18" height="18" viewBox="0 0 18 18" fill="none" stroke="currentColor" stroke-width="1.4" aria-hidden="true"><path d="M2 9h13M10 4l5 5-5 5"/></svg>';

  /* ---------- menu ---------- */
  var menu = $(".menu");
  if (menu) {
    menu.addEventListener("click", function () {
      var nav = $(".nav");
      var open = nav.classList.toggle("open");
      menu.setAttribute("aria-expanded", open ? "true" : "false");
    });
  }

  /* ---------- company search ---------- */
  var indexPromise = null;
  function loadIndex() {
    if (!indexPromise) {
      indexPromise = fetch("/search-index.json").then(function (r) { return r.json(); }).catch(function () { return []; });
    }
    return indexPromise;
  }
  function norm(s) { return String(s || "").toLowerCase().replace(/[^a-z0-9&]+/g, " ").trim(); }
  function match(rows, q) {
    q = norm(q);
    if (!q) return [];
    var digits = q.replace(/\D/g, "");
    var out = [];
    rows.forEach(function (r) {
      var t = r.t.toLowerCase(), n = norm(r.n), score = -1;
      if (t === q) score = 0;
      else if (n.indexOf(q) === 0 || norm(r.s).indexOf(q) === 0) score = 1;
      else if (t.indexOf(q) === 0) score = 2;
      else if ((" " + n).indexOf(" " + q) >= 0) score = 3;
      else if (n.indexOf(q) >= 0) score = 4;
      else if (digits && digits.length >= 3 && r.c.replace(/^0+/, "").indexOf(digits.replace(/^0+/, "")) === 0) score = 5;
      if (score >= 0) out.push([score, r]);
    });
    out.sort(function (a, b) { return a[0] - b[0] || a[1].n.localeCompare(b[1].n); });
    return out.slice(0, 8).map(function (x) { return x[1]; });
  }
  $$("form[data-search]").forEach(function (form) {
    var input = $("input", form), list = $(".results", form), sel = -1, current = [];
    function render() {
      if (!input.value.trim()) { list.hidden = true; list.innerHTML = ""; return; }
      loadIndex().then(function (rows) {
        current = match(rows, input.value);
        sel = current.length ? 0 : -1;
        list.innerHTML = current.length ? current.map(function (r, k) {
          return '<li role="presentation"><a role="option" href="/company/' + esc(r.c) + '/" aria-selected="' + (k === sel) + '">' +
            esc(r.n) + "<span>" + esc(r.t || ("CIK " + r.c)) + "</span></a></li>";
        }).join("") : '<li class="none">No company in this build matches.</li>';
        list.hidden = false;
      });
    }
    function mark() {
      $$("a", list).forEach(function (a, k) { a.setAttribute("aria-selected", k === sel ? "true" : "false"); });
    }
    input.addEventListener("focus", loadIndex);
    input.addEventListener("input", render);
    input.addEventListener("keydown", function (e) {
      if (list.hidden || !current.length) return;
      if (e.key === "ArrowDown") { sel = Math.min(sel + 1, current.length - 1); mark(); e.preventDefault(); }
      else if (e.key === "ArrowUp") { sel = Math.max(sel - 1, 0); mark(); e.preventDefault(); }
      else if (e.key === "Escape") { list.hidden = true; }
    });
    form.addEventListener("submit", function (e) {
      if (!input.value.trim()) return;
      e.preventDefault();
      loadIndex().then(function (rows) {
        var m = current.length ? current : match(rows, input.value);
        var r = m[Math.max(sel, 0)];
        if (r) location.href = "/company/" + r.c + "/";
        else location.href = "/companies/?q=" + encodeURIComponent(input.value);
      });
    });
    document.addEventListener("click", function (e) { if (!form.contains(e.target)) list.hidden = true; });
  });

  /* search panel under the nav */
  var panel = $("#searchpanel");
  $$("[data-open-search]").forEach(function (a) {
    a.addEventListener("click", function (e) {
      if (!panel) return;
      e.preventDefault();
      panel.hidden = !panel.hidden;
      if (!panel.hidden) { var i = $("input", panel); if (i) i.focus(); }
    });
  });
  $$("[data-close-search]").forEach(function (b) { b.addEventListener("click", function () { panel.hidden = true; }); });

  /* long tables: show a page of rows at a time (data-page on the table) */
  function paginate(table, reset) {
    var size = parseInt(table.getAttribute("data-page") || "0", 10);
    if (!size) return;
    if (!window.matchMedia("(max-width:759px)").matches) return;  /* phones only; wide screens keep the full table */
    if (reset || !table._lim) table._lim = size;
    var rows = $$("tbody tr", table).filter(function (tr) { return !tr.hidden; });
    rows.forEach(function (tr, k) { tr.classList.toggle("pg", k >= table._lim); });
    var btn = table._more;
    if (!btn) {
      btn = table._more = document.createElement("button");
      btn.type = "button"; btn.className = "btn ghost pgmore";
      btn.addEventListener("click", function () { table._lim += size; paginate(table, false); });
      table.parentNode.insertBefore(btn, table.nextSibling);
    }
    var left = rows.length - table._lim;
    btn.hidden = left <= 0;
    btn.textContent = "Show " + Math.min(size, left) + " more (" + left + " left)";
  }

  /* companies page: filter the table as you type, and from ?q= */
  var coTable = $("#companies");
  if (coTable) {
    var coInput = $("#co-q"), empty = $(".empty");
    var filterCo = function () {
      var q = norm(coInput.value), shown = 0;
      $$("tbody tr", coTable).forEach(function (tr) {
        var ok = !q || norm(tr.getAttribute("data-name")).indexOf(q) >= 0;
        tr.hidden = !ok; if (ok) shown++;
      });
      if (empty) empty.hidden = shown > 0;
      paginate(coTable, true);
    };
    var q0 = new URLSearchParams(location.search).get("q");
    if (q0) { coInput.value = q0; }
    coInput.addEventListener("input", filterCo);
    filterCo();
  }

  /* ---------- table filters ---------- */
  $$(".filters[data-filter]").forEach(function (box) {
    var table = document.getElementById(box.getAttribute("data-filter"));
    var count = $(".count", box), selects = $$("select", box);
    function apply() {
      var shown = 0, rows = $$("tbody tr", table);
      rows.forEach(function (tr) {
        var ok = selects.every(function (s) { return !s.value || tr.getAttribute("data-" + s.getAttribute("data-key")) === s.value; });
        tr.hidden = !ok; if (ok) shown++;
      });
      if (count) count.textContent = shown + " of " + rows.length + " match";
      paginate(table, true);
    }
    var qs = new URLSearchParams(location.search);
    selects.forEach(function (s) {
      var k = s.getAttribute("data-key"), v = qs.get(k);
      if (v && $$("option", s).some(function (o) { return o.value === v; })) {
        s.value = v;
        var d = table.closest("details"); if (d) d.open = true;
      }
      s.addEventListener("change", function () {
        var q = new URLSearchParams(location.search);
        if (s.value) q.set(k, s.value); else q.delete(k);
        var str = q.toString();
        history.replaceState(null, "", location.pathname + (str ? "?" + str : "") + location.hash);
        apply();
      });
    });
    apply();
  });
  $$(".filters[data-filter-feed]").forEach(function (box) {
    var sel = $("select", box), feed = box.parentNode.querySelector(".feed");
    sel.addEventListener("change", function () {
      $$(".it", feed).forEach(function (it) { it.hidden = !!sel.value && it.getAttribute("data-kind") !== sel.value; });
    });
  });

  /* "show all" rows */
  $$("[data-more]").forEach(function (b) {
    b.addEventListener("click", function () {
      var t = b.previousElementSibling && b.previousElementSibling.querySelector(".more-rows");
      if (t) t.classList.add("open");
      b.hidden = true;
    });
  });

  /* ---------- company page: selected inquiry ---------- */
  var panels = $("[data-panels]");
  if (panels) {
    var select = function (id, scroll) {
      var p = document.getElementById("d-" + id);
      if (!p) return false;
      $$(".inqd", panels).forEach(function (x) { x.hidden = x !== p; });
      $$("[data-inq]").forEach(function (tr) { tr.classList.toggle("sel", tr.getAttribute("data-inq") === id); });
      if (scroll && window.matchMedia("(max-width:1279px)").matches) panels.scrollIntoView({ behavior: "smooth", block: "start" });
      return true;
    };
    $$("[data-select]").forEach(function (a) {
      a.addEventListener("click", function (e) {
        if (e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return;
        var id = a.getAttribute("data-select");
        if (select(id, true)) { e.preventDefault(); history.replaceState(null, "", "#" + id); }
      });
    });
    var h = location.hash.slice(1);
    if (h && select(h, false)) {
      var row = document.getElementById(h);
      if (row) row.scrollIntoView({ block: "center" });
    }
  }

  /* ---------- company page: load every change with full text ---------- */
  function words(s) { return String(s || "").split(/\s+/).filter(Boolean); }
  function wordDiff(oldT, newT) {
    var a = words(oldT), b = words(newT);
    var pre = 0;
    while (pre < a.length && pre < b.length && a[pre] === b[pre]) pre++;
    var suf = 0;
    while (suf < a.length - pre && suf < b.length - pre && a[a.length - 1 - suf] === b[b.length - 1 - suf]) suf++;
    var A = a.slice(pre, a.length - suf), B = b.slice(pre, b.length - suf);
    var mid = [];
    if (A.length * B.length > 2500000) {
      if (A.length) mid.push(["-", A]);
      if (B.length) mid.push(["+", B]);
    } else {
      var n = A.length, m = B.length, i, j;
      var L = new Array(n + 1);
      for (i = 0; i <= n; i++) L[i] = new Uint16Array(m + 1);
      for (i = n - 1; i >= 0; i--) for (j = m - 1; j >= 0; j--)
        L[i][j] = A[i] === B[j] ? L[i + 1][j + 1] + 1 : Math.max(L[i + 1][j], L[i][j + 1]);
      i = 0; j = 0;
      var push = function (op, w) {
        var last = mid[mid.length - 1];
        if (last && last[0] === op) last[1].push(w); else mid.push([op, [w]]);
      };
      while (i < n && j < m) {
        if (A[i] === B[j]) { push("=", A[i]); i++; j++; }
        else if (L[i + 1][j] >= L[i][j + 1]) { push("-", A[i]); i++; }
        else { push("+", B[j]); j++; }
      }
      while (i < n) push("-", A[i++]);
      while (j < m) push("+", B[j++]);
    }
    var parts = [];
    var ctx = 40;
    var head = a.slice(0, pre), tail = a.slice(a.length - suf);
    if (head.length) parts.push(esc((head.length > ctx + 5 ? "… " + head.slice(-ctx).join(" ") : head.join(" "))));
    mid.forEach(function (x) {
      var t = esc(x[1].join(" "));
      if (x[0] === "=") parts.push(x[1].length > 2 * ctx + 5 ? esc(x[1].slice(0, ctx).join(" ")) + " … " + esc(x[1].slice(-ctx).join(" ")) : t);
      else parts.push(x[0] === "-" ? "<del>" + t + "</del>" : "<ins>" + t + "</ins>");
    });
    if (tail.length) parts.push(esc(tail.length > ctx + 5 ? tail.slice(0, ctx).join(" ") + " …" : tail.join(" ")));
    return parts.join(" ");
  }
  var SECTION = { legal_proceedings: "Legal proceedings", contingencies: "Contingencies note", risk_factors: "Risk factors" };
  var CHANGE = { added: "Added", modified: "Reworded", removed: "No longer in the text" };
  var TAGS = { government_inquiry: "Government inquiry", litigation: "Litigation", settlement: "Settlement", amount: "Amount",
               amount_changed: "Amount changed", outcome_stated: "Outcome stated" };
  function flink(f) {
    if (!f) return "";
    var t = esc(f.form) + " · " + esc(fmtDate(f.filed_date));
    return /^https:\/\/www\.sec\.gov\//.test(f.url || "") ? '<a class="f" href="' + esc(f.url) + '" rel="noopener">' + t + "</a>" : "<span>" + t + "</span>";
  }
  $$("[data-load-changes]").forEach(function (box) {
    var cik = box.getAttribute("data-load-changes"), btn = $("button", box);
    var feed = box.parentNode.querySelector("[data-feed]");
    btn.addEventListener("click", function () {
      btn.disabled = true;
      btn.firstChild.textContent = "Loading changes ";
      fetch("/api/v1/company/" + cik + ".json").then(function (r) { return r.json(); }).then(function (co) {
        var filings = {};
        co.filings.forEach(function (f) { filings[f.accession] = f; });
        return Promise.all(co.change_files.map(function (cf) {
          return fetch("/api/v1/" + cf.path).then(function (r) { return r.json(); });
        })).then(function (files) {
          var all = [];
          files.forEach(function (f) { f.changes.forEach(function (c) { if ((c.tags || []).indexOf("boilerplate") < 0) all.push(c); }); });
          all.sort(function (x, y) {
            var a = (filings[x.to_accession] || {}).filed_date || "", b = (filings[y.to_accession] || {}).filed_date || "";
            return a < b ? 1 : a > b ? -1 : (y.materiality || 0) - (x.materiality || 0);
          });
          render(all, filings);
        });
      }).catch(function () {
        btn.disabled = false;
        btn.firstChild.textContent = "Could not load the change files. Try again ";
      });
    });
    function render(all, filings) {
      var page = 50, shown = 0, kind = "";
      var bar = document.createElement("div");
      bar.className = "filters";
      bar.innerHTML = '<label>Section <select><option value="">All sections</option>' +
        Object.keys(SECTION).map(function (k) { return '<option value="' + k + '">' + SECTION[k] + "</option>"; }).join("") +
        '</select></label><span class="sm count" aria-live="polite"></span>';
      feed.parentNode.insertBefore(bar, feed);
      var more = document.createElement("button");
      more.type = "button"; more.className = "btn"; more.innerHTML = "Show more " + ARROW;
      box.innerHTML = ""; box.appendChild(more);
      function list() { return kind ? all.filter(function (c) { return c.kind === kind; }) : all; }
      function item(c) {
        var f1 = filings[c.from_accession], f2 = filings[c.to_accession];
        var body = c.change_type === "modified" ? wordDiff(c.old_text, c.new_text)
          : c.change_type === "added" ? "<ins>" + esc(c.new_text) + "</ins>" : "<del>" + esc(c.old_text) + "</del>";
        var tags = (c.tags || []).filter(function (t) { return t !== "boilerplate"; }).map(function (t) {
          return '<span class="chip t">' + esc(TAGS[t] || t) + "</span>";
        }).join("");
        return '<div class="it" data-rec="change"><div class="sm">' + esc(fmtDate(f2 && f2.filed_date)) + '</div><div><div class="sm">' +
          esc(SECTION[c.kind] || c.kind) + '</div></div><div><span class="chip m">' + esc(CHANGE[c.change_type] || c.change_type) + "</span>" +
          tags + '<div class="diff q">' + body + '</div></div><div class="sm links">' + flink(f2) + "<span>compared with</span>" + flink(f1) + "</div></div>";
      }
      function draw(reset) {
        var l = list();
        if (reset) { feed.innerHTML = ""; shown = 0; }
        var html = l.slice(shown, shown + page).map(item).join("");
        feed.insertAdjacentHTML("beforeend", html);
        shown = Math.min(shown + page, l.length);
        $(".count", bar).textContent = shown + " of " + l.length + " shown";
        more.hidden = shown >= l.length;
      }
      $("select", bar).addEventListener("change", function (e) { kind = e.target.value; draw(true); });
      more.addEventListener("click", function () { draw(false); });
      draw(true);
    }
  });

  /* ---------- motion: sections rise into view, the network drifts ---------- */
  var calm = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  if (!calm && "IntersectionObserver" in window) {
    var io = new IntersectionObserver(function (es) {
      es.forEach(function (e) { if (e.isIntersecting) { e.target.classList.add("in"); io.unobserve(e.target); } });
    }, { rootMargin: "0px 0px -8% 0px" });
    $$("main > .sec > .wrap, .netfig, .hero .stats").forEach(function (el) {
      if (el.getBoundingClientRect().top > window.innerHeight * 0.92) { el.classList.add("rv"); io.observe(el); }
    });
    /* never leave content hidden: reveal on scroll if the observer missed it, and everything after a few seconds */
    var showSeen = function (all) {
      $$(".rv:not(.in)").forEach(function (el) {
        if (all || el.getBoundingClientRect().top < window.innerHeight) { el.classList.add("in"); io.unobserve(el); }
      });
    };
    window.addEventListener("scroll", function () { showSeen(false); }, { passive: true });
    setTimeout(function () { showSeen(true); }, 3500);
  }
  var net = $(".net");
  if (net) {
    var nodes = {}, lines = $$("line", net).map(function (l) {
      return { el: l, a: l.getAttribute("data-a"), b: l.getAttribute("data-b") };
    });
    $$("g[data-id]", net).forEach(function (g, k) {
      nodes[g.getAttribute("data-id")] = { el: g, x: +g.getAttribute("data-x"), y: +g.getAttribute("data-y"),
        cx: +g.getAttribute("data-x"), cy: +g.getAttribute("data-y"), ph: k * 2.399, amp: g.classList.contains("ag") ? 7 : 4 };
    });
    var focus = function (id) {
      net.classList.toggle("focus", !!id);
      var keep = {};
      lines.forEach(function (l) {
        var on = !!id && (l.a === id || l.b === id);
        l.el.classList.toggle("hi", on);
        if (on) { keep[l.a] = keep[l.b] = true; }
      });
      Object.keys(nodes).forEach(function (k) { nodes[k].el.classList.toggle("dim", !!id && !keep[k]); });
    };
    Object.keys(nodes).forEach(function (k) {
      var el = nodes[k].el;
      el.addEventListener("mouseenter", function () { focus(k); });
      el.addEventListener("mouseleave", function () { focus(null); });
    });
    if (!calm && window.requestAnimationFrame) {
      var tick = function (t) {
        for (var k in nodes) {
          var n = nodes[k];
          n.cx = n.x + Math.sin(t / 2600 + n.ph) * n.amp;
          n.cy = n.y + Math.cos(t / 3300 + n.ph * 1.7) * n.amp;
          n.el.setAttribute("transform", "translate(" + n.cx.toFixed(2) + " " + n.cy.toFixed(2) + ")");
        }
        for (var i = 0; i < lines.length; i++) {
          var a = nodes[lines[i].a], b = nodes[lines[i].b], e = lines[i].el;
          e.setAttribute("x1", a.cx.toFixed(2)); e.setAttribute("y1", a.cy.toFixed(2));
          e.setAttribute("x2", b.cx.toFixed(2)); e.setAttribute("y2", b.cy.toFixed(2));
        }
        window.requestAnimationFrame(tick);
      };
      window.requestAnimationFrame(tick);
    }
  }
})();
