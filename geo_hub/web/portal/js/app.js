// AGBot Farm portal shell: hash router, view mounting, service worker
// registration, install prompt, and the offline banner.

import { endpoints, OFFLINE_EVENT, logout, notificationsSummary } from "./api.js";
import { clearSession, getBrowserIdentity, getToken, isLoggedIn, setBrowserIdentity } from "./auth.js";
import { renderLogin } from "./views/login.js";
import { renderAddField } from "./views/add-field.js";
import { renderHome } from "./views/home.js";
import { renderReports } from "./views/reports.js";
import { renderField } from "./views/field.js";

const view = document.getElementById("view");
const tabBar = document.getElementById("tab-bar");
const logoutButton = document.getElementById("logout-button");
const installButton = document.getElementById("install-button");
const notificationBadge = document.getElementById("notification-badge");
const offlineBanner = document.getElementById("offline-banner");

const authMessage = document.getElementById("auth-message");
const googleLink = document.getElementById("google-link");
const query = new URLSearchParams(window.location.search);
const returnToMap = query.get("return_to") === "/";
let browserConfig = { google: false, cookieLogin: false };

function showAuthMessage(message) {
  authMessage.textContent = message;
  authMessage.hidden = !message;
}

// --- Router -----------------------------------------------------------------

/** Parse "#/field/f-1" into {name: "field", param: "f-1"}. */
function parseRoute() {
  const hash = window.location.hash || "#/home";
  const segments = hash.replace(/^#\//, "").split("/").filter(Boolean);
  return { name: segments[0] || "home", param: segments[1] || null };
}

async function mountRoute() {
  const route = parseRoute();

  if (!isLoggedIn() && browserConfig.gateway) {
    window.location.replace("/_identity/login");
    return;
  }
  if (!isLoggedIn() && route.name !== "login") {
    window.location.hash = "#/login";
    return;
  }
  if (isLoggedIn() && route.name === "login") {
    window.location.hash = "#/home";
    return;
  }

  const loggedIn = isLoggedIn();
  tabBar.hidden = !loggedIn;
  logoutButton.hidden = !loggedIn;
  const identity = getBrowserIdentity();
  googleLink.hidden = !(browserConfig.google && identity && !identity.google_linked);

  view.innerHTML = "";
  switch (route.name) {
    case "login":
      renderLogin(view, { ...browserConfig, returnToMap });
      break;
    case "reports":
      renderReports(view);
      break;
    case "field":
      renderField(view, route.param);
      break;
    case "add-field":
      renderAddField(view);
      break;
    case "home":
    default:
      renderHome(view);
      break;
  }

  for (const tab of tabBar.querySelectorAll(".tab")) {
    tab.classList.toggle("active", tab.dataset.tab === route.name);
  }

  if (loggedIn) {
    refreshNotificationBadge();
  } else {
    notificationBadge.hidden = true;
  }
}

async function refreshNotificationBadge() {
  try {
    const summary = await notificationsSummary();
    const count =
      (summary.unread_reports || 0) + (summary.alerts_last_7d || 0);
    notificationBadge.textContent = String(count);
    notificationBadge.hidden = count === 0;
  } catch {
    // Badge is best-effort; offline or auth errors already surface elsewhere.
  }
}

window.addEventListener("hashchange", mountRoute);

// --- Logout -----------------------------------------------------------------

logoutButton.addEventListener("click", async () => {
  try {
    await logout();
  } catch (error) {
    if (error.status !== 401 && getBrowserIdentity()) {
      showAuthMessage("Could not sign out. Check your connection and try again.");
      return;
    }
  }
  showAuthMessage("");
  clearSession();
  if (browserConfig.gateway) {
    window.location.replace("/_identity/signed-out");
    return;
  }
  window.location.hash = "#/login";
});

// --- Offline banner ----------------------------------------------------------

function setOffline(offline) {
  offlineBanner.hidden = !offline;
}

window.addEventListener("online", () => setOffline(false));
window.addEventListener("offline", () => setOffline(true));
window.addEventListener(OFFLINE_EVENT, () => setOffline(true));
setOffline(!navigator.onLine);

// --- Install prompt ----------------------------------------------------------

let deferredInstallPrompt = null;

window.addEventListener("beforeinstallprompt", (event) => {
  event.preventDefault();
  deferredInstallPrompt = event;
  installButton.hidden = false;
});

installButton.addEventListener("click", async () => {
  if (!deferredInstallPrompt) {
    return;
  }
  deferredInstallPrompt.prompt();
  await deferredInstallPrompt.userChoice;
  deferredInstallPrompt = null;
  installButton.hidden = true;
});

window.addEventListener("appinstalled", () => {
  deferredInstallPrompt = null;
  installButton.hidden = true;
});

// --- Service worker ----------------------------------------------------------

if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("/portal/sw.js").catch(() => {
    // The app still works fully online without the service worker.
  });
}

async function startPortal() {
  const [config, identity] = await Promise.allSettled([
    fetch(endpoints.browserConfig, { cache: "no-store" }).then(response =>
      response.ok ? response.json() : null),
    fetch(endpoints.me, { cache: "no-store" }).then(response =>
      response.ok ? response.json() : null),
  ]);
  if (config.status === "fulfilled" && config.value) {
    browserConfig = {
      google: config.value.google,
      cookieLogin: config.value.cookie_login,
      gateway: config.value.gateway === true,
    };
    if (browserConfig.gateway) clearSession();
  }
  if (identity.status === "fulfilled" && identity.value) setBrowserIdentity(identity.value);

  if (returnToMap && !getBrowserIdentity() && getToken()) {
    try {
      const response = await fetch(endpoints.me, {
        headers: { Authorization: `Bearer ${getToken()}` },
        cache: "no-store",
      });
      if (response.status === 401) clearSession();
    } catch {
      // The map will show the request error once it is retried.
    }
  }
  if (returnToMap && isLoggedIn()) {
    window.location.replace("/?auth=complete");
    return;
  }
  const result = query.get("auth");
  if (result === "failed") {
    showAuthMessage(isLoggedIn()
      ? "Google sign-in could not be completed. Try again from your Atlas account."
      : "Google sign-in could not be completed. Link your Google account after signing in with an access code.");
  } else if (result === "linked") {
    showAuthMessage("Google account linked. You can now sign in with Google.");
  }
  if (result) {
    const current = new URL(window.location.href);
    current.searchParams.delete("auth");
    window.history.replaceState(null, "", current);
  }
  mountRoute();
}

startPortal();
