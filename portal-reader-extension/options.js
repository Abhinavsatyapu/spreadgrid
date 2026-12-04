const $ = (id) => document.getElementById(id);

async function load() {
  const bag = await chrome.storage.local.get(["config"]);
  const c = bag.config || {};
  $("deskUrl").value = c.deskUrl || "https://grid-desk.onrender.com";
  $("secret").value = c.secret || "";
  $("symbols").value = c.symbols || "SPY, QQQ, AAPL, MSFT, NVDA, AMZN, META, TSLA, AMD, JPM";
  $("days").value = c.days || "5";
  $("enabled").checked = c.enabled !== false;
}

$("save").onclick = async () => {
  const config = {
    deskUrl: $("deskUrl").value.trim().replace(/\/$/, ""),
    secret: $("secret").value,
    symbols: $("symbols").value,
    days: $("days").value.trim() || "5",
    enabled: $("enabled").checked
  };
  await chrome.storage.local.set({ config });
  const allowed = config.deskUrl === "https://grid-desk.onrender.com" || config.deskUrl.startsWith("https://grid-desk.onrender.com/");
  $("msg").textContent = allowed
    ? "Saved. The next poll uses these settings."
    : "Saved. This package may only call https://grid-desk.onrender.com until that host is added under host_permissions.";
  chrome.runtime.sendMessage({ type: "poll-now" }).catch(() => {});
};

load();
