// Drives the real control panel page in jsdom against a live panel server (fake cluster).
// Usage: node ui_check.mjs BASE_URL
import { JSDOM } from "jsdom";
const base = process.argv[2];
const dom = await JSDOM.fromURL(base + "/", { runScripts: "dangerously", resources: "usable", pretendToBeVisual: true });
const w = dom.window, d = w.document;
w.fetch = (u, o) => fetch(new URL(u, base), o);   // jsdom has no fetch; use Node's, same origin
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let fails = 0;
const check = (name, ok) => { console.log((ok ? "  PASS  " : "  FAIL  ") + name); if (!ok) fails++; };
await sleep(1500);
const $ = (id) => d.getElementById(id);
const sliders = [...d.querySelectorAll("input[type=range]")];
check("five sliders rendered", sliders.length === 5);
const want = { users: [1, 200, 50], spawn_rate: [1, 20, 5], duration: [30, 300, 120], max_replicas: [1, 5, 5], cpu_target: [20, 100, 50] };
for (const [k, [mn, mx, df]] of Object.entries(want)) {
  const s = $("s-" + k);
  check(`${k}: min ${mn}, max ${mx}, default ${df}`, +s.min === mn && +s.max === mx && +s.value === df);
}
$("s-users").value = "137"; $("s-users").dispatchEvent(new w.Event("input"));
check("slider value shown immediately", $("o-users").textContent.startsWith("137"));
check("summary updates immediately", $("selected-config").textContent.includes("137 users"));
d.querySelector("[data-preset=heavy]").click();
check("Heavy preset applies", $("s-users").value === "150" && $("s-cpu_target").value === "40");
d.querySelector("[data-preset=light]").click();
check("Light preset applies", $("s-users").value === "20");
$("btn-reset").click();
check("Restore Default Settings resets sliders", $("s-users").value === "50" && $("s-duration").value === "120" && $("s-max_replicas").value === "5");
check("idle: Start enabled, Stop disabled", !$("btn-start").disabled && $("btn-stop").disabled);
check("status shows Idle", $("status-badge").textContent === "Idle");
check("cluster metrics shown", /\d/.test($("m-hpa").textContent) && $("m-pods").textContent.length > 0);
$("s-duration").value = "30"; $("s-duration").dispatchEvent(new w.Event("input"));
$("btn-start").click();
await sleep(3500);
check("running: sliders and presets disabled", sliders.every((s) => s.disabled) && [...d.querySelectorAll("[data-preset]")].every((b) => b.disabled));
check("running: Start disabled, Stop enabled", $("btn-start").disabled && !$("btn-stop").disabled);
check("running: reset disabled", $("btn-reset").disabled);
check("live users/requests displayed", +$("m-total").textContent.replace(/,/g, "") > 0 && +$("m-users").textContent.replace(/,/g, "") > 0);
check("status badge is a running state", ["Running", "Scaling Up"].includes($("status-badge").textContent));
$("btn-stop").click();
for (let i = 0; i < 80 && $("status-badge").textContent !== "Completed"; i++) await sleep(500);
check("Completed state shown", $("status-badge").textContent === "Completed");
check("results card visible", !$("results-card").hidden && $("results").textContent.includes("restored"));
check("closing banner shown", !$("closing-banner").hidden);
check("controls locked after completion", $("btn-start").disabled);
w.close();
console.log("ui failures:", fails);
process.exit(fails ? 1 : 0);
