"use strict";
(function () {
  var COLORS = ["#2557d6", "#1b7f43", "#b26a00", "#c62828", "#7a4fd0", "#00838f", "#ad1457", "#5d4037", "#546e7a", "#827717"];
  var W = 600, H = 180;

  function el(tag, text, parent) {
    var e = document.createElement(tag);
    if (text) { e.textContent = text; }
    parent.appendChild(e);
    return e;
  }
  function fmt(v) { return Number(v.toFixed(v < 1 ? 3 : 1)).toString(); }
  function clock(t) { return new Date(t * 1000).toLocaleTimeString(); }

  function draw(chart, d, box) {
    var card = el("section", "", box);
    card.className = "card";
    el("h2", chart.title + " (" + chart.unit + ")", card);
    var max = 0;
    chart.series.forEach(function (s) { s.points.forEach(function (p) { max = Math.max(max, p[1]); }); });
    if (!chart.series.length) { el("p", "No samples yet.", card); }
    max = max || 1;
    var cv = el("canvas", "", card);
    cv.width = W; cv.height = H; cv.className = "plot";
    var g = cv.getContext("2d");
    chart.series.forEach(function (s, i) {
      g.strokeStyle = COLORS[i % COLORS.length];
      g.lineWidth = 2;
      g.beginPath();
      s.points.forEach(function (p, j) {
        var x = (p[0] - d.start) / (d.end - d.start) * W;
        var y = H - 4 - p[1] / max * (H - 10);
        if (j) { g.lineTo(x, y); } else { g.moveTo(x, y); }
      });
      g.stroke();
    });
    el("small", clock(d.start) + " to " + clock(d.end) + " · top of chart = " + fmt(max), card);
    var list = el("ul", "", card);
    chart.series.forEach(function (s, i) {
      var last = s.points[s.points.length - 1];
      var li = el("li", (s.name === "value" ? "Latest" : s.name) + ": " + (last ? fmt(last[1]) : "-"), list);
      li.style.color = COLORS[i % COLORS.length];
    });
    el("code", chart.query, card);
  }

  function poll() {
    fetch("/api/metrics", { cache: "no-store" })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        var err = document.getElementById("data-error");
        err.hidden = !d.error;
        err.textContent = d.error || "";
        if (d.error) { return; }  // keep the last graphs on screen
        var box = document.getElementById("charts");
        box.textContent = "";
        d.charts.forEach(function (c) { draw(c, d, box); });
      })
      .catch(function () {
        var err = document.getElementById("data-error");
        err.hidden = false;
        err.textContent = "The control panel is not reachable. The graphs below are the last data received.";
      })
      .then(function () { setTimeout(poll, 5000); });
  }
  poll();
})();
