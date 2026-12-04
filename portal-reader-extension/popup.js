const $ = (id) => document.getElementById(id);

function when(iso) {
  if (!iso) return "never";
  const s = Math.round((Date.now() - Date.parse(iso)) / 1000);
  if (s < 60) return s + "s ago";
  if (s < 3600) return Math.round(s / 60) + "m ago";
  return Math.round(s / 3600) + "h ago";
}

async function render() {
  const st = await chrome.runtime.sendMessage({ type: "get-state" });
  $("pill").textContent = !st.hasSecret ? "needs secret" : st.enabled ? "polling" : "paused";
  $("pill").className = st.hasSecret && st.enabled ? "ok" : "bad";
  $("signin").hidden = !st.signIn;
  $("list").innerHTML = (st.feeds || []).map((f) => {
    const err = f.signIn ? "Open portal to sign in" : (f.error || "");
    const ok = f.okAt && !err;
    return `<div class="row"><div class="id">${f.id}</div><div class="${ok ? "ok" : err ? "bad" : "mut"}">${ok ? "ok" : err ? "error" : "—"}</div><div class="mut">every ${f.every}s · ${when(f.okAt || f.at)}</div><div class="mut">${err ? err : ""}</div></div>`;
  }).join("") || `<div class="row"><div class="mut">No polls yet.</div></div>`;
}

$("open").onclick = () => chrome.tabs.create({ url: "https://gex-source-corrected.dashboards.pertsoft.xyz/" });
$("opt").onclick = () => chrome.runtime.openOptionsPage();
$("now").onclick = async () => { $("now").disabled = true; await chrome.runtime.sendMessage({ type: "poll-now" }); $("now").disabled = false; render(); };
render();
