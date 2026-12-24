"use strict";
(function () {
  var $ = function (id) { return document.getElementById(id); };
  var KEYS = [];
  var cfg = null;           // /api/config
  var last = null;          // last /api/state
  var formInit = false;

  function fmtTime(s) {
    s = Math.max(0, Math.round(s || 0));
    return Math.floor(s / 60) + ":" + String(s % 60).padStart(2, "0");
  }
  function fmtNum(n) { return Number(n || 0).toLocaleString(); }
  function unitLabel(p, v) { return v + " " + p.unit; }

  function buildSliders() {
    var box = $("sliders");
    box.textContent = "";
    cfg.params.forEach(function (p) {
      KEYS.push(p.key);
      var row = document.createElement("div");
      row.className = "row";
      var lab = document.createElement("label");
      lab.htmlFor = "s-" + p.key;
      lab.textContent = p.label;
      var out = document.createElement("output");
      out.id = "o-" + p.key;
      out.htmlFor = "s-" + p.key;
      var inp = document.createElement("input");
      inp.type = "range"; inp.id = "s-" + p.key;
      inp.min = p.min; inp.max = p.max; inp.step = 1; inp.value = p.default;
      inp.addEventListener("input", function () { showValue(p.key); updateSummary(); });
      var hint = document.createElement("small");
      hint.textContent = p.min + " to " + p.max + " " + p.unit;
      row.append(lab, out, inp, hint);
      box.appendChild(row);
      showValue(p.key);
    });
  }
  function paramOf(key) { return cfg.params.filter(function (p) { return p.key === key; })[0]; }
  function showValue(key) { $("o-" + key).textContent = unitLabel(paramOf(key), $("s-" + key).value); }
  function readForm() {
    var o = {};
    KEYS.forEach(function (k) { o[k] = parseInt($("s-" + k).value, 10); });
    return o;
  }
  function setForm(values) {
    KEYS.forEach(function (k) { $("s-" + k).value = values[k]; showValue(k); });
    updateSummary();
  }
  function describe(v) {
    return v.users + " users, " + v.spawn_rate + "/s spawn, " + v.duration + " s, pods " +
      v.min_replicas + "-" + v.max_replicas + ", CPU target " + v.cpu_target + "%";
  }
  function updateSummary() {
    var applied = last && last.config && last.busy ? last.config : null;
    $("selected-config").textContent = describe(applied || readForm());
  }

  function render(s) {
    last = s;
    var badge = $("status-badge");
    badge.textContent = s.status;
    badge.className = "badge " + s.status.toLowerCase().replace(/\s+/g, "-");
    $("m-status").textContent = s.status;
    $("status-message").textContent = s.message || "";
    var phase = "";
    if (s.phase_elapsed_s != null && s.status === "Scaling Down" && s.phase_timeout_s) {
      phase = "waiting " + fmtTime(s.phase_elapsed_s) + " of at most " + fmtTime(s.phase_timeout_s);
    }
    $("m-phase").textContent = phase;

    var err = $("error-banner");
    err.hidden = !s.error;
    err.textContent = s.error || "";
    var cl = $("closing-banner");
    if (s.closing_in_s != null) {
      cl.hidden = false;
      cl.textContent = "Demo finished. This panel closes in " + Math.ceil(s.closing_in_s) +
        " s. Run ./demo.sh again for another run.";
    } else { cl.hidden = true; }

    $("m-users").textContent = fmtNum(s.load.users);
    $("m-rps").textContent = s.load.rps;
    $("m-total").textContent = fmtNum(s.load.total_requests);
    $("m-failed").textContent = fmtNum(s.load.failed_requests);
    $("m-elapsed").textContent = fmtTime(s.load.elapsed_s) +
      (s.load.duration_s ? " / " + fmtTime(s.load.duration_s) : "");
    var pct = s.load.duration_s ? Math.min(100, 100 * s.load.elapsed_s / s.load.duration_s) : 0;
    $("progress").style.width = pct + "%";

    var c = s.cluster;
    if (c) {
      $("m-hpa").textContent = c.hpa_current;
      $("m-hpa-sub").textContent = "desired " + c.hpa_desired + ", max " + c.hpa_max;
      $("m-pods").textContent = c.available_replicas + " (ready " + c.ready_replicas + ")";
      $("m-cpu").textContent = (c.cpu_utilization == null ? "-" : c.cpu_utilization + "%") +
        " / " + (c.cpu_target == null ? "-" : c.cpu_target + "%");
    } else {
      $("m-hpa").textContent = "-"; $("m-hpa-sub").textContent = s.cluster_error || "";
      $("m-pods").textContent = "-"; $("m-cpu").textContent = "-";
    }

    // Controls: locked while a test is running (or the demo has finished).
    var locked = s.busy || (s.status === "Completed" && !s.can_start);
    KEYS.forEach(function (k) { $("s-" + k).disabled = locked; });
    document.querySelectorAll("[data-preset]").forEach(function (b) { b.disabled = locked; });
    $("btn-start").disabled = !s.can_start;
    $("btn-stop").disabled = !s.can_stop && s.status !== "Preparing";
    $("btn-reset").disabled = locked;
    if (s.busy && s.config) { setForm(s.config); }  // page reloaded mid-run
    updateSummary();

    var rc = $("results-card");
    if (s.results) {
      rc.hidden = false;
      var r = s.results, dl = $("results");
      dl.textContent = "";
      [
        ["Configuration", describe(r.settings)],
        ["Load duration", r.load_duration_s + " s" + (r.stopped_early ? " (stopped early)" : "")],
        ["Total requests", fmtNum(r.total_requests)],
        ["Failed requests", fmtNum(r.failed_requests) + " (" + r.failure_rate_pct + "%)"],
        ["Requests per second", "average " + r.average_rps + ", peak " + r.peak_rps],
        ["Peak replicas", r.peak_replicas],
        ["First scale-up", r.first_scale_up_s == null ? "not observed" : r.first_scale_up_s + " s after load started"],
        ["Scale-down", r.scale_down_s == null ? "n/a" : "back to " + r.settings.min_replicas + " pod(s) " + r.scale_down_s + " s after load stopped"],
        ["Original HPA settings", r.hpa_restored ? "restored" : "NOT restored"]
      ].forEach(function (kv) {
        var dt = document.createElement("dt"), dd = document.createElement("dd");
        dt.textContent = kv[0]; dd.textContent = kv[1];
        dl.append(dt, dd);
      });
    } else { rc.hidden = true; }

    var ol = $("events");
    ol.textContent = "";
    s.events.slice().reverse().forEach(function (e) {
      var li = document.createElement("li"), t = document.createElement("span");
      t.textContent = e.t; li.append(t, document.createTextNode(e.msg));
      ol.appendChild(li);
    });
  }

  function post(path, body) {
    return fetch(path, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {})
    }).then(function (r) { return r.json().then(function (j) { return { ok: r.ok, body: j }; }); });
  }
  function showError(msg) {
    var err = $("error-banner"); err.hidden = false; err.textContent = msg;
  }
  function onResult(res) {
    if (res.ok) { render(res.body); return; }
    var msg = res.body.error || "Request failed.";
    if (res.body.fields) { msg += "\n" + Object.keys(res.body.fields).map(function (k) { return "- " + res.body.fields[k]; }).join("\n"); }
    showError(msg);
  }

  function poll() {
    fetch("/api/state", { cache: "no-store" })
      .then(function (r) { return r.json(); })
      .then(function (s) { $("offline-banner").hidden = true; render(s); })
      .catch(function () { $("offline-banner").hidden = false; });
  }

  function init() {
    fetch("/api/config").then(function (r) { return r.json(); }).then(function (c) {
      cfg = c;
      buildSliders();
      $("link-grafana").href = c.links.grafana;
      $("link-netscope").href = c.links.netscope;
      document.querySelectorAll("[data-preset]").forEach(function (b) {
        b.addEventListener("click", function () { setForm(cfg.presets[b.dataset.preset]); });
      });
      $("btn-reset").addEventListener("click", function () { setForm(cfg.defaults); });
      $("btn-start").addEventListener("click", function () {
        $("btn-start").disabled = true;
        post("/api/start", readForm()).then(onResult).catch(function () { showError("Could not reach the control panel."); });
      });
      $("btn-stop").addEventListener("click", function () {
        $("btn-stop").disabled = true;
        post("/api/stop", {}).then(onResult).catch(function () { showError("Could not reach the control panel."); });
      });
      formInit = true;
      updateSummary();
      poll();
      setInterval(poll, 1000);
    }).catch(function () { $("offline-banner").hidden = false; setTimeout(init, 2000); });
  }
  init();
})();
