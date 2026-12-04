// Wakes the service worker every 15s for feeds faster than chrome.alarms (wallflow).
setInterval(() => {
  chrome.runtime.sendMessage({ type: "fast-tick" }).catch(() => {});
}, 15000);
