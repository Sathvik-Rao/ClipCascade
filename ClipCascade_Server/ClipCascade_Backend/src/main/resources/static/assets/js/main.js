/* -----------------------------------------
   ==========  GLOBAL CONSTANTS  ===========
   ----------------------------------------- */
const SELECTORS = {
  // User Section
  userSection: "#user-section",
  brokerUrlInput: "#broker-url",
  connectBtn: "#connect",
  disconnectBtn: "#disconnect",
  sendBtn: "#send",
  conversationTable: "#conversation",
  conversationBody: "#channel",
  statusMessage: "#status-message",

  // Header / Common
  updateLink: "#update-link",
  serverVersion: "#server-version",
  advanceLink: "#advance-link",
  changeUsernameLink: "#change-username-link",
  changePasswordLink: "#change-password-link",
  logoutLink: "#logout-link",
  logoutAllDevicesLink: "#logout-all-devices-link",
  maxMessageSize: "#max-message-size",
  user: "#user-name",
  donateLink: "#donate-link",

  // Admin Section
  adminSection: "#admin-section",
  loadUsersBtn: "#load-users-btn",
  revokeAllSessionsBtn: "#revoke-all-sessions-btn",
  usersTableBody: "#users-tbody",
  usersTable: "#users-table",
  adminUsersSearch: "#admin-users-search",
  adminUsersPager: "#admin-users-pager",
  openAddUserModalBtn: "#open-add-user-modal-btn",

  // Modals: Add User
  addUserModal: "#add-user-modal",
  addUserForm: "#add-user-form",
  addUsernameInput: "#add-username-input",
  addPasswordInput: "#add-password-input",
  addEnabledSelect: "#add-enabled-select",

  // Modals: Edit User
  editUserModal: "#edit-user-modal",
  editUserForm: "#edit-user-form",
  editUserOldUsername: "#edit-user-old-username",
  editUserNewUsername: "#edit-user-new-username",
  editUserNewPassword: "#edit-user-new-password",
  editUserEnabled: "#edit-user-enabled",

  // Modals: Change Password
  changePasswordModal: "#change-password-modal",
  changePasswordForm: "#change-password-form",
  changePasswordCurrent: "#change-password-current",
  changePasswordNew: "#change-password-new",
  changePasswordConfirm: "#change-password-confirm",
  changePasswordError: "#change-password-error",
  changePasswordClose: "#change-password-close",
  changeUsernameModal: "#change-username-modal",
  changeUsernameForm: "#change-username-form",
  changeUsernameNew: "#change-username-new",
  changeUsernameCurrent: "#change-username-current",
  changeUsernameError: "#change-username-error",
  changeUsernameClose: "#change-username-close",
};

const ENDPOINTS = {
  whoami: "/whoami",
  defaultPasswordStatus: "/admin/default-password-status",
  logout: "/logout",
  logoutAllDevices: "/logout-session",
  csrfToken: "/csrf-token",
  adminUsers: "/admin/users",
  adminUsersPage: "/admin/users/page",
  adminRegisterUser: "/admin/register-user",
  adminDeleteUser: "/admin/delete-user",
  adminToggleUserStatus: "/admin/toggle-user-status",
  adminUpdateUserPassword: "/admin/update-user-password",
  adminUpdateUsername: "/admin/update-username",
  updatePassword: "/update-password",
  maxMessageSize: "/max-message-size",
  websocketSend: "/app/cliptext",
  websocketReceive: "/user/queue/cliptext",
  adminLogoutUserSession: "/admin/logout-user-session",
  adminLogoutAllSessions: "/admin/logout-all-sessions",
  serverVersion: "/server-version",
  latestServerVersion: "/latest-server-version",
  serverMode: "/server-mode",
  stunUrl: "/stun-url",
  donationStatus: "/donation-status",
};

// server mode
// "P2S" => peer to server  (STOMP approach)
// "P2P" => peer to peer (WebRTC mesh)
let CURRENT_MODE = "P2S";

// STOMP references for P2S
let stompClient = null;
let clipboardSendGeneration = 0;

// P2P references
let p2pSignalingWebSocket = null;
let myPeerId = null;
let peerConnections = {}; // key = peerId, value = RTCPeerConnection
let dataChannels = {}; // key = peerId, value = RTCDataChannel
const peerReceiveLimits = new Map();
// The web client monitors raw messages and has no local receive limit.
const P2P_MONITOR_CAPABILITIES = JSON.stringify({
  _cc_keepalive: true,
  capabilities: { version: 1, transferFormats: ["ccb1"], receiveLimitBytes: null },
});
let heartbeatIntervalId = null; // for 20s keep-alive on P2P
let stunConfig = { iceServers: [] }; // will be loaded from /stun-url
const P2P_CONNECTION_TIMEOUT_MS = 90000;
let roomPeers = new Set();
let pendingPeerList = null;
const peerConnectionDeadlines = new Map();
const peerRetryTimers = new Map();
const peerRetryAttempts = new Map();
const peerOperations = new Map();
const pendingPeerIce = new WeakMap();

// Common
let monitoringRequested = false;
let monitoringGeneration = 0;
let reconnectTimer = null;
let connectionTimer = null;
let reconnectAttempts = 0;

let CSRF_TOKEN = null;
let MAX_MESSAGE_SIZE = null; // in MiB
let CSRF_HEADER_NAME = "X-CSRF-TOKEN";

function compareReleaseVersions(latest, installed) {
  const parse = (value) => {
    if (typeof value !== "string" || !/^[0-9]+\.[0-9]+\.[0-9]+$/.test(value.trim())) {
      throw new Error("Invalid release version");
    }
    const parts = value.trim().split(".").map(Number);
    if (!parts.every(Number.isSafeInteger)) {
      throw new Error("Invalid release version");
    }
    return parts;
  };
  const remote = parse(latest);
  const current = parse(installed);
  for (let i = 0; i < remote.length; i++) {
    if (remote[i] !== current[i]) {
      return remote[i] > current[i] ? 1 : -1;
    }
  }
  return 0;
}

/* -----------------------------------------
         ============  ON DOCUMENT READY  =========
         ----------------------------------------- */
$(function () {
  // Keep navigation usable before the account requests have completed.
  const navigationToggle = document.getElementById("navigation-toggle");
  navigationToggle.addEventListener("click", () => {
    const expanded = navigationToggle.getAttribute("aria-expanded") !== "true";
    navigationToggle.setAttribute("aria-expanded", String(expanded));
    document.getElementById("account-navigation").classList.toggle("is-open", expanded);
  });

  // Prevent form submissions from reloading the page
  $("form").on("submit", (e) => e.preventDefault());

  // 1) Fetch CSRF token
  fetchCsrfToken()
    // 2) Fetch Server Mode
    .then(fetchServerMode)
    // 3) Fetch Max Message Size
    .then(fetchMaxMessageSize)
    // 4) Then fetch user info
    .then(fetchCurrentUser)
    // 5) Then finalize UI (admin vs user)
    .then((userData) => {
      // Always show the user section
      showSection(SELECTORS.userSection);

      // Set the username in the Navbar
      $(SELECTORS.user).text(userData.username);

      // If user is Admin, show Admin Section and change username button
      if (userData.role === "ADMIN") {
        showSection(SELECTORS.advanceLink);
        showSection(SELECTORS.changeUsernameLink);
        showSection(SELECTORS.adminSection);
        initAdvancedNavigation();
      }

      // Show the read-only server version to every signed-in user.
      fetchServerVersion()
        .then((serverVersion) => {
          $(SELECTORS.serverVersion).text(`Version v${serverVersion.version}`);
          fetchLatestServerVersion()
            .then((latestServerVersion) => {
              const comparison = compareReleaseVersions(latestServerVersion.server, serverVersion.version);
              if (comparison === 0) {
                $(SELECTORS.serverVersion).text(`Version v${serverVersion.version} (latest)`);
              } else if (comparison > 0 && userData.role === "ADMIN") {
                $(SELECTORS.updateLink).text(
                  `🔄 Update (${serverVersion.version} ➞ ${latestServerVersion.server})`
                );
                showSection(SELECTORS.updateLink);
              }
            })
            .catch(() => {});
        })
        .catch(() => {});

      // Initialize event handlers
      initEventHandlers();
      if (userData.role === "ADMIN") {
        showDefaultPasswordWarning();
      }

      // Auto-populate the default WebSocket/Signaling URL
      autoPopulateWebSocketURL();
    })
    // 6) Fetch Donation Status
    .then(fetchDonationStatus)
    // 7) Show Donate Link
    .then((donationData) => {
      if (donationData.enabled) {
        $(SELECTORS.donateLink).show();
      }
    })
    .catch((err) => {
      console.error("Failed to initialize page:", err);
    });
});

/* -----------------------------------------
         ============  INIT EVENT HANDLERS  ========
         ----------------------------------------- */
function initEventHandlers() {
  // HOME (User) Section event bindings
  $(SELECTORS.connectBtn).click(onConnectClick);
  $(SELECTORS.disconnectBtn).click(onDisconnectClick);
  $(SELECTORS.sendBtn).click(onSendClick);

  // Header links
  $(SELECTORS.changeUsernameLink).click(onChangeUsernameClick);
  $(SELECTORS.changePasswordLink).click(onChangePasswordClick);
  $(SELECTORS.logoutLink).click(onLogoutClick);
  $(SELECTORS.logoutAllDevicesLink).click(onLogoutAllDevicesClick);

  const defaultPasswordDialog = document.getElementById("default-password-dialog");
  $("#default-password-warning-change").click(onChangePasswordClick);
  $("#default-password-change").click(() => {
    defaultPasswordDialog.close();
    onChangePasswordClick();
  });
  $("#default-password-later").click(() => defaultPasswordDialog.close());

  // Admin Section
  $(SELECTORS.loadUsersBtn).click(loadAllUsers);
  $(SELECTORS.revokeAllSessionsBtn).click(revokeAllUserSessions);
  $(SELECTORS.openAddUserModalBtn).click(() =>
    showModal(SELECTORS.addUserModal)
  );

  // Add User Modal form submission
  $(SELECTORS.addUserForm).submit(onAddUserSubmit);

  // Change Password modal
  $(SELECTORS.changePasswordForm).submit(onChangePasswordSubmit);
  $(SELECTORS.changePasswordClose).click(hideChangePasswordModal);

  // Change Username modal
  $(SELECTORS.changeUsernameForm).submit(onChangeUsernameSubmit);
  $(SELECTORS.changeUsernameClose).click(hideChangeUsernameModal);
  $("#add-user-modal-close").click(hideAddUserModal);
  $("#edit-user-modal-close").click(hideEditUserModal);

  // Edit User Modal form submission
  $(SELECTORS.editUserForm).submit(onEditUserSubmit);
}

/* -----------------------------------------
                ==========  MODE DECISION  =========
                ----------------------------------------- */
function onConnectClick() {
  if (monitoringRequested) return;
  monitoringRequested = true;
  reconnectAttempts = 0;
  const generation = ++monitoringGeneration;
  updateMonitoringControls(false);
  showStatusMessage("Connecting to monitoring…", "info");
  connectMonitoring(generation);
}

async function connectMonitoring(generation) {
  try {
    // A failed WebSocket handshake does not expose HTTP authentication status.
    // Probe the session before each attempt so expired logins stop retrying.
    const user = await $.ajax({ url: ENDPOINTS.whoami, dataType: "json", cache: false });
    if (!monitoringRequested || generation !== monitoringGeneration) return;
    if (!user || typeof user.username !== "string") {
      monitoringSessionExpired();
      return;
    }
    if (!(await refreshMonitoringSettings(generation))) return;
    if (CURRENT_MODE === "P2S") connectStomp(generation);
    else await connectP2P(generation);
  } catch (error) {
    if (!monitoringRequested || generation !== monitoringGeneration) return;
    if (error.status === 401 || error.status === 403 || error.status === 200) {
      // Redirects to the HTML login page produce a JSON parse error with HTTP 200.
      monitoringSessionExpired();
    } else {
      scheduleMonitoringReconnect(generation);
    }
  }
}

async function refreshMonitoringSettings(generation) {
  const current = () => monitoringRequested && generation === monitoringGeneration;
  const request = (url) => $.ajax({ url, dataType: "json", cache: false, timeout: 10000 });
  let mode;
  try {
    const data = await request(ENDPOINTS.serverMode);
    mode = data && data.mode;
  } catch (error) {
    // Older servers may not expose discovery. Keep the page's existing mode
    // only for a missing endpoint, not for outages or expired sessions.
    if (error.status !== 404) throw error;
    mode = CURRENT_MODE;
  }
  if (!current()) return false;
  if (mode !== "P2P" && mode !== "P2S") throw new Error("Unsupported server mode");

  let maxSize = "∞";
  let iceServers = [];
  if (mode === "P2P") {
    const data = await request(ENDPOINTS.stunUrl);
    if (!data || typeof data.url !== "string") throw new Error("Invalid server STUN URL");
    if (data.url) iceServers = [{ urls: data.url }];
  } else {
    const data = await request(ENDPOINTS.maxMessageSize);
    if (!data || typeof data.maxmessagesize !== "number" ||
        !Number.isFinite(data.maxmessagesize) || data.maxmessagesize < 0) {
      throw new Error("Invalid server message size limit");
    }
    maxSize = data.maxmessagesize;
  }
  if (!current()) return false;

  // Commit a complete configuration together. Detach old callbacks and peers
  // before starting the newly selected transport.
  disconnectStomp();
  disconnectP2P();
  clearTimeout(connectionTimer);
  connectionTimer = null;
  const changed = mode !== CURRENT_MODE;
  CURRENT_MODE = mode;
  MAX_MESSAGE_SIZE = maxSize;
  stunConfig = { iceServers };
  if (changed) autoPopulateWebSocketURL();
  $(SELECTORS.maxMessageSize).text(
    `Max Message Size: ${maxSize}${mode === "P2S" ? " MiB" : ""}`
  );
  return true;
}

function updateMonitoringControls(connected) {
  $(SELECTORS.connectBtn).prop("disabled", monitoringRequested);
  $(SELECTORS.disconnectBtn).prop("disabled", !monitoringRequested);
  $(SELECTORS.sendBtn).prop("disabled", !connected);
  if (connected) $(SELECTORS.conversationTable).show();
}

function scheduleMonitoringReconnect(generation) {
  if (!monitoringRequested || generation !== monitoringGeneration || reconnectTimer !== null) return;
  updateMonitoringControls(false);
  const delay = Math.min(1000 * 2 ** Math.min(reconnectAttempts++, 5), 30000);
  showStatusMessage(`Connection lost. Retrying in ${delay / 1000} seconds…`, "warning");
  reconnectTimer = setTimeout(() => {
    reconnectTimer = null;
    connectMonitoring(generation);
  }, delay);
}

function monitoringSessionExpired() {
  onDisconnectClick();
  showStatusMessage("Your session expired or was revoked. Please log in again.", "warning");
  window.location.href = "/login?expired";
}

function onSendClick() {
  const textVal = $("#ws_text").val() || "";
  if (!textVal.trim()) return;

  // Send to STOMP or P2P
  if (CURRENT_MODE === "P2S") {
    sendTextToServerStomp(textVal).catch(error => showStatusMessage(`Send failed: ${error.message}`, "danger"));
  } else {
    sendTextToPeers(textVal).catch(error => showStatusMessage(`Send failed: ${error.message}`, "danger"));
  }

  // Log *locally* in the monitoring
  displayIncomingMessage({ payload: textVal, type: "text" });
}

function onDisconnectClick() {
  monitoringRequested = false;
  ++monitoringGeneration;
  clearTimeout(reconnectTimer);
  clearTimeout(connectionTimer);
  reconnectTimer = connectionTimer = null;
  disconnectStomp();
  disconnectP2P();
  updateMonitoringControls(false);
  $(SELECTORS.conversationTable).hide();
  $(SELECTORS.conversationBody).empty();
  showStatusMessage("Monitoring disconnected.", "warning");
}

/* -----------------------------------------
                    ==========  UTILITY  ==========
                    ----------------------------------------- */
function showSection(selector) {
  $(selector).css("display", "block");
}
function hideSection(selector) {
  $(selector).css("display", "none");
}
function showStatusMessage(message, type) {
  // type can be 'success', 'danger', 'warning', 'info'
  const statusMessageElem = $(SELECTORS.statusMessage);
  statusMessageElem
    .removeClass("alert-success alert-danger alert-warning alert-info")
    .addClass(`alert alert-${type}`)
    .text(message)
    .show();
}
function hideStatusMessage() {
  $(SELECTORS.statusMessage).hide();
}
function escapeHtml(text) {
  if (!text) return "";
  return text
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#039;");
}
function autoPopulateWebSocketURL() {
  const currentUrl = window.location.href;
  const urlParts = currentUrl.split("/");
  const protocol = currentUrl.startsWith("https://") ? "wss" : "ws";
  const domain = urlParts[2];

  if (CURRENT_MODE === "P2S") {
    const defaultWsUrl = `${protocol}://${domain}/clipsocket`;
    $(SELECTORS.brokerUrlInput).val(defaultWsUrl);
  } else {
    const defaultWsUrl = `${protocol}://${domain}/p2psignaling`;
    $(SELECTORS.brokerUrlInput).val(defaultWsUrl);
  }
}
function base64EncodeUnicode(str) {
  const utf8Bytes = new TextEncoder().encode(str);
  let binary = "";
  for (let i = 0; i < utf8Bytes.length; i++) {
    binary += String.fromCharCode(utf8Bytes[i]);
  }
  return btoa(binary);
}
async function downloadFile(filename, base64Content, button) {
  if (button && button.disabled) return;
  if (button) {
    button.disabled = true;
    button.textContent = "Preparing…";
  }
  const status = button ? button.closest("td").querySelector(".download-status") : null;
  const report = (message) => {
    if (status) status.textContent = message;
    else showStatusMessage(message, "info");
  };
  report("Preparing download…");
  let url;
  let a;
  try {
    // Let the browser paint the pending state before decoding the payload.
    await new Promise((resolve) => setTimeout(resolve, 0));
    const bytes = Uint8Array.from(atob(base64Content), (char) => char.charCodeAt(0));
    const blob = new Blob([bytes], { type: "text/plain;charset=utf-8" });
    url = URL.createObjectURL(blob);
    a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    report(`Download started: ${filename}. Check your browser's downloads for progress.`);
  } catch (error) {
    console.error("Failed to start download:", error);
    report("Download failed to start. Please try again.");
  } finally {
    if (a) a.remove();
    // Allow the browser time to consume the object URL.
    if (url) setTimeout(() => URL.revokeObjectURL(url), 60000);
    if (button) {
      button.disabled = false;
      button.textContent = "Download";
    }
  }
}
function copyToClipboard(text) {
  navigator.clipboard
    .writeText(text)
    .then(() => console.log("Text copied to clipboard."))
    .catch((err) => {
      console.error("Could not copy text: ", err);
      alert("Failed to copy to clipboard.");
    });
}
function showModal(modalSelector) {
  $(modalSelector).css("display", "flex");
}
function hideModal(modalSelector) {
  $(modalSelector).css("display", "none");
}
function hideAddUserModal() {
  hideModal(SELECTORS.addUserModal);
}
function hideEditUserModal() {
  hideModal(SELECTORS.editUserModal);
}
function hideChangePasswordModal() {
  hideModal(SELECTORS.changePasswordModal);
  $(SELECTORS.changePasswordForm)[0]?.reset();
  $(SELECTORS.changePasswordError).hide().text("");
}
function showChangePasswordModal() {
  $(SELECTORS.changePasswordForm)[0]?.reset();
  $(SELECTORS.changePasswordError).hide().text("");
  showModal(SELECTORS.changePasswordModal);
  $(SELECTORS.changePasswordCurrent).trigger("focus");
}
function hideChangeUsernameModal() {
  hideModal(SELECTORS.changeUsernameModal);
  $(SELECTORS.changeUsernameForm)[0]?.reset();
  $(SELECTORS.changeUsernameError).hide().text("");
}
function showChangeUsernameModal() {
  $(SELECTORS.changeUsernameForm)[0]?.reset();
  $(SELECTORS.changeUsernameError).hide().text("");
  showModal(SELECTORS.changeUsernameModal);
  $(SELECTORS.changeUsernameNew).trigger("focus");
}
function validateUsername(username) {
  return (
    username &&
    username.length > 0 &&
    !username.startsWith(" ") &&
    !username.endsWith(" ")
  );
}

/* -----------------------------------------
         ============  FETCH FUNCTIONS  ===========
         ----------------------------------------- */
function fetchCurrentUser() {
  return new Promise((resolve, reject) => {
    $.ajax({
      url: ENDPOINTS.whoami,
      method: "GET",
      success: (data) => {
        resolve(data);
      },
      error: (err) => {
        console.error("Failed to fetch user info:", err);
        reject(err);
      },
    });
  });
}
function fetchServerVersion() {
  return new Promise((resolve, reject) => {
    $.ajax({
      url: ENDPOINTS.serverVersion,
      method: "GET",
      success: (data) => {
        resolve(data);
      },
      error: (err) => {
        console.error("Failed to fetch server version:", err);
        reject(err);
      },
    });
  });
}
function fetchLatestServerVersion() {
  return new Promise((resolve, reject) => {
    $.ajax({
      url: ENDPOINTS.latestServerVersion,
      method: "GET",
      success: (data) => {
        resolve(data);
      },
      error: (err) => {
        console.error("Failed to fetch latest server version:", err);
        reject(err);
      },
    });
  });
}
function fetchCsrfToken() {
  return new Promise((resolve, reject) => {
    $.ajax({
      url: ENDPOINTS.csrfToken,
      method: "GET",
      success: (data) => {
        CSRF_TOKEN = data.token;
        if (data.headerName) {
          CSRF_HEADER_NAME = data.headerName;
        }
        // Setup a global AJAX beforeSend to attach the CSRF token
        $.ajaxSetup({
          beforeSend: function (xhr) {
            xhr.setRequestHeader(CSRF_HEADER_NAME, CSRF_TOKEN);
          },
        });
        resolve();
      },
      error: (err) => {
        console.error("Failed to fetch CSRF token:", err);
        reject(err);
      },
    });
  });
}
function fetchMaxMessageSize() {
  return new Promise((resolve, reject) => {
    if (CURRENT_MODE === "P2P") {
      // Set max message size to "infinite" for P2P mode
      MAX_MESSAGE_SIZE = "∞";
      $(SELECTORS.maxMessageSize).text(`Max Message Size: ${MAX_MESSAGE_SIZE}`);
      resolve();
    } else {
      $.ajax({
        url: ENDPOINTS.maxMessageSize,
        method: "GET",
        success: (data) => {
          MAX_MESSAGE_SIZE = data.maxmessagesize;
          $(SELECTORS.maxMessageSize).text(
            `Max Message Size: ${MAX_MESSAGE_SIZE} MiB`
          );
          resolve();
        },
        error: (err) => {
          console.error("Failed to fetch max message size:", err);
          $(SELECTORS.maxMessageSize).text("Max Message Size: Unknown");
          reject(err);
        },
      });
    }
  });
}
function fetchServerMode() {
  return new Promise((resolve, reject) => {
    $.ajax({
      url: ENDPOINTS.serverMode,
      method: "GET",
      success: (data) => {
        if (data && data.mode) {
          CURRENT_MODE = data.mode; // "P2S" or "P2P"
        }
        resolve();
      },
      error: (err) => {
        console.error("Failed to fetch server mode:", err);
        // fallback is P2S
        CURRENT_MODE = "P2S";
        resolve();
      },
    });
  });
}
function fetchDonationStatus() {
  return new Promise((resolve, reject) => {
    $.ajax({
      url: ENDPOINTS.donationStatus,
      method: "GET",
      success: (data) => {
        resolve(data);
      },
      error: (err) => {
        console.error("Failed to fetch donation status:", err);
        resolve({ enabled: false });
      },
    });
  });
}

/* -----------------------------------------
               ==========  STOMP (P2S)  ==========
               ----------------------------------------- */
function connectStomp(generation) {
  const client = new StompJs.Client({
    brokerURL: $(SELECTORS.brokerUrlInput).val(),
    connectHeaders: {
      "x-clipcascade-recipient-updates": "1",
      "x-clipcascade-binary": "ccb1",
      "x-clipcascade-receive-limit": "unlimited",
      "x-clipcascade-no-self-echo": "true", // Sent text is already logged locally.
    },
    heartbeatIncoming: 20000,
    heartbeatOutgoing: 0,
    connectionTimeout: 15000,
    reconnectDelay: 0, // Both modes use the authenticated retry loop above.
  });
  client._ccRecipients = new ClipCascadeRelay.RelayRecipients();
  stompClient = client;
  const current = () => monitoringRequested && generation === monitoringGeneration && stompClient === client;
  client.onConnect = () => {
    if (!current()) return;
    reconnectAttempts = 0;
    updateMonitoringControls(true);
    showStatusMessage("Connected to WebSocket server (P2S).", "success");
    client.subscribe(ENDPOINTS.websocketReceive, (res) => {
      if (!current()) return;
      const binary = res.headers["content-type"]?.split(";")[0] === ClipCascadeBinary.CONTENT_TYPE;
      if (binary) {
        displayBinaryMessage(ClipCascadeBinary.decodeFrame(res.binaryBody)).catch(error => console.warn("Invalid binary clipboard", error));
      } else {
        const message = JSON.parse(res.body);
        if (!client._ccRecipients.accept(message)) displayIncomingMessage(message);
      }
    });
  };
  client.onWebSocketClose = () => {
    if (!current()) return;
    client._ccRecipients.reset();
    stompClient = null;
    client.deactivate();
    scheduleMonitoringReconnect(generation);
  };
  client.onWebSocketError = (error) => {
    if (current()) showStatusMessage("WebSocket connection failed. Waiting to retry…", "warning");
    console.error("WebSocket error:", error);
  };
  client.onStompError = () => {
    if (!current()) return;
    stompClient = null;
    client.deactivate();
    scheduleMonitoringReconnect(generation);
  };
  client.activate();
}

function disconnectStomp() {
  clipboardSendGeneration++;
  const client = stompClient;
  stompClient = null;
  if (client) { client._ccRecipients.reset(); client.deactivate(); }
}

async function binaryRelayRecipients(client) {
  const cached = client._ccRecipients.get();
  if (cached) return cached;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 3000);
  try {
    const response = await fetch('/clipbinary/recipients', {credentials: 'same-origin', cache: 'no-store', signal: controller.signal});
    const fallback = response.ok ? ClipCascadeBinary.recipients(await response.json()) : null;
    return client._ccRecipients.get() || fallback;
  } catch (_) { return null; }
  finally { clearTimeout(timer); }
}

async function sendTextToServerStomp(textVal) {
  const generation = ++clipboardSendGeneration;
  const client = stompClient;
  if (!client?.connected) return;
  const message = textClipboardMessage(textVal);
  const plan = await binaryRelayRecipients(client);
  if (generation !== clipboardSendGeneration || client !== stompClient || !client.connected) return;
  if (plan?.binary.length) {
    const raw = await ClipCascadeBinary.encodeContent(textVal, 'text');
    if (generation !== clipboardSendGeneration || client !== stompClient || !client.connected) return;
    client.publish({destination: '/app/clipbinary',
      headers: {'content-type': ClipCascadeBinary.CONTENT_TYPE, 'x-clipcascade-recipients': plan.binary.join(',')},
      binaryBody: ClipCascadeBinary.encodeFrame(raw, 'text', message.metadata)});
  }
  if (!plan || plan.legacy.length) client.publish({
    destination: ENDPOINTS.websocketSend,
    headers: plan ? {'x-clipcascade-recipients': plan.legacy.join(',')} : {},
    body: JSON.stringify(message),
  });
}

async function displayBinaryMessage(message) {
  let payload;
  if (message.metadata?.isFragmented === true) {
    // Log each wire fragment immediately; monitoring does not reassemble transfers.
    payload = JSON.stringify({format: 'ccb1', encrypted: message.encrypted,
      encoding: 'base64', data: ClipCascadeBinary.toBase64(message.payload)});
  } else if (message.encrypted) {
    const raw = message.payload;
    const n = raw[0];
    if (!Number.isInteger(n) || n < 8 || n > 32 || raw.length < 1 + n + 16) throw new Error('Invalid encrypted binary payload');
    // The web monitor has no encryption key. Preserve its encrypted-envelope view.
    payload = JSON.stringify({format: 'ccb1', nonce: ClipCascadeBinary.toBase64(raw.subarray(1, 1 + n)),
      tag: ClipCascadeBinary.toBase64(raw.subarray(1 + n, 1 + n + 16)),
      ciphertext: ClipCascadeBinary.toBase64(raw.subarray(1 + n + 16))});
  } else payload = await ClipCascadeBinary.decodeContent(message.payload, message.type);
  displayIncomingMessage({payload, type: message.type, metadata: message.metadata});
}

/* -----------------------------------------
               ==========  P2P WEBRTC  ==========
               ----------------------------------------- */
async function connectP2P(generation) {
  const signalingUrl = $(SELECTORS.brokerUrlInput).val();
  if (!monitoringRequested || generation !== monitoringGeneration) return;
  const socket = new WebSocket(signalingUrl);
  p2pSignalingWebSocket = socket;
  const current = () => monitoringRequested && generation === monitoringGeneration && p2pSignalingWebSocket === socket;
  connectionTimer = setTimeout(() => {
    if (current()) socket.close();
  }, 15000);
  socket.onopen = () => {
    if (!current()) return;
    clearTimeout(connectionTimer);
    connectionTimer = null;
    reconnectAttempts = 0;
    updateMonitoringControls(true);
    showStatusMessage("Connected to Signaling server (P2P).", "success");
  };
  socket.onmessage = (evt) => {
    if (current()) handleSignalingMessage(JSON.parse(evt.data));
  };
  socket.onclose = () => {
    if (!current()) return;
    clearTimeout(connectionTimer);
    connectionTimer = null;
    p2pSignalingWebSocket = null;
    closePeerConnections();
    scheduleMonitoringReconnect(generation);
  };
  socket.onerror = () => {
    if (current()) socket.close();
  };
}

function closePeerConnections() {
  if (heartbeatIntervalId) clearInterval(heartbeatIntervalId);
  heartbeatIntervalId = null;
  peerReceiveLimits.clear();
  roomPeers.clear();
  pendingPeerList = null;
  for (const peerId in peerConnections) disposePeerConnection(peerId);
  peerOperations.clear();
  peerRetryAttempts.clear();
  peerConnections = {};
  dataChannels = {};
  myPeerId = null;
}

function disconnectP2P() {
  clipboardSendGeneration++;
  const socket = p2pSignalingWebSocket;
  p2pSignalingWebSocket = null;
  if (socket) socket.close();
  if (heartbeatIntervalId) clearInterval(heartbeatIntervalId);
  heartbeatIntervalId = null;
  closePeerConnections();
}

function handleSignalingMessage(msg) {
  const type = msg.type || "";
  switch (type) {
    case "ASSIGNED_ID":
      if (myPeerId && myPeerId !== msg.peerId) closePeerConnections();
      myPeerId = msg.peerId;
      console.log("Assigned myPeerId:", myPeerId);
      if (pendingPeerList !== null) handlePeerListUpdate(pendingPeerList);
      break;
    case "PEER_LIST":
      handlePeerListUpdate(msg.peers || []);
      break;
    case "OFFER":
      handleOffer(msg);
      break;
    case "ANSWER":
      handleAnswer(msg);
      break;
    case "ICE_CANDIDATE":
      handleIceCandidateMsg(msg);
      break;
    default:
      console.log("Unknown signaling message:", msg);
      break;
  }
}

// Tie-break logic: Only create an offer if myPeerId < peerId
function handlePeerListUpdate(peers) {
  roomPeers = new Set(peers);
  if (!myPeerId) {
    pendingPeerList = peers;
    return;
  }
  pendingPeerList = null;
  peers.forEach((peerId) => {
    if (peerId === myPeerId) return; // Ignore self
    if (!peerConnections[peerId]) {
      const initiator = myPeerId < peerId;
      createPeerConnection(peerId, initiator);
    }
  });

  // If any leftover peers are gone from the list, close them
  for (const pid in peerConnections) {
    if (!peers.includes(pid)) {
      disposePeerConnection(pid);
      peerRetryAttempts.delete(pid);
      peerOperations.delete(pid);
    }
  }
}

function cancelPeerConnectionDeadline(peerId) {
  clearTimeout(peerConnectionDeadlines.get(peerId));
  peerConnectionDeadlines.delete(peerId);
}

function disposePeerConnection(peerId) {
  peerReceiveLimits.delete(peerId);
  cancelPeerConnectionDeadline(peerId);
  clearTimeout(peerRetryTimers.get(peerId));
  peerRetryTimers.delete(peerId);
  const pc = peerConnections[peerId];
  const channel = dataChannels[peerId];
  delete peerConnections[peerId];
  delete dataChannels[peerId];
  if (channel) {
    channel.onopen = channel.onclose = channel.onmessage = null;
    channel.close();
  }
  if (pc) {
    pc.onicecandidate = pc.ondatachannel = pc.onconnectionstatechange = null;
    pc.close();
  }
}

function recoverPeerTransport(peerId, pc) {
  const current = () => monitoringRequested && myPeerId && roomPeers.has(peerId) &&
    peerConnections[peerId] === pc;
  if (!current() || dataChannels[peerId]?.readyState === "open" || peerRetryTimers.has(peerId)) return;
  const attempt = peerRetryAttempts.get(peerId) || 0;
  const delay = Math.min(2 ** Math.min(attempt, 5), 30) * 1000;
  console.warn("P2P: scheduling peer recovery", peerId, pc.connectionState, delay);
  peerRetryTimers.set(peerId, setTimeout(() => {
    if (!current()) return;
    peerRetryTimers.delete(peerId);
    if (dataChannels[peerId]?.readyState === "open") return;
    peerRetryAttempts.set(peerId, Math.min(attempt + 1, 5));
    disposePeerConnection(peerId);
    createPeerConnection(peerId, myPeerId < peerId);
  }, delay));
}

function runPeerOperation(peerId, operation) {
  const next = (peerOperations.get(peerId) || Promise.resolve())
    .then(operation).catch(error => console.error("P2P operation failed", peerId, error));
  peerOperations.set(peerId, next);
  return next;
}

async function flushPendingPeerIce(pc) {
  const candidates = pendingPeerIce.get(pc) || [];
  pendingPeerIce.delete(pc);
  for (const candidate of candidates) await pc.addIceCandidate(candidate);
}

function createPeerConnection(peerId, initiator) {
  console.log(
    `Creating peer connection for ${peerId}. Initiator: ${initiator}`
  );
  const pc = new RTCPeerConnection(stunConfig);
  peerConnections[peerId] = pc;

  pc.onicecandidate = (event) => {
    if (peerConnections[peerId] === pc && event.candidate) {
      sendSignalingMessage({
        type: "ICE_CANDIDATE",
        fromPeerId: myPeerId,
        toPeerId: peerId,
        candidate: event.candidate,
      });
    }
  };

  pc.ondatachannel = (event) => {
    const channel = event.channel;
    if (peerConnections[peerId] !== pc) {
      channel.close();
      return;
    }
    setupDataChannel(peerId, channel);
  };

  pc.onconnectionstatechange = () => {
    if (pc.connectionState === "failed" || pc.connectionState === "closed") {
      recoverPeerTransport(peerId, pc);
    }
  };
  cancelPeerConnectionDeadline(peerId);
  peerConnectionDeadlines.set(peerId, setTimeout(() => {
    if (peerConnections[peerId] !== pc) return;
    peerConnectionDeadlines.delete(peerId);
    if (dataChannels[peerId]?.readyState === "open") return;
    console.warn("P2P: data channel did not open within 90s", peerId,
      pc.connectionState, pc.iceConnectionState, pc.signalingState);
    recoverPeerTransport(peerId, pc);
  }, P2P_CONNECTION_TIMEOUT_MS));

  // If we are the initiator, create data channel + send offer
  if (initiator) {
    const channel = pc.createDataChannel("cliptext");
    setupDataChannel(peerId, channel);

    pc.createOffer()
      .then((offer) => {
        if (peerConnections[peerId] === pc) return pc.setLocalDescription(offer);
      })
      .then(() => {
        if (peerConnections[peerId] !== pc) return;
        sendSignalingMessage({
          type: "OFFER",
          fromPeerId: myPeerId,
          toPeerId: peerId,
          offer: pc.localDescription,
        });
      })
      .catch((err) => {
        console.error("Failed to create/send offer:", err);
      });
  }
}

function setupDataChannel(peerId, channel) {
  if (dataChannels[peerId] !== channel) peerReceiveLimits.delete(peerId);
  dataChannels[peerId] = channel;
  channel.binaryType = "arraybuffer";
  channel.onopen = () => {
    if (dataChannels[peerId] !== channel) return;
    cancelPeerConnectionDeadline(peerId);
    clearTimeout(peerRetryTimers.get(peerId));
    peerRetryTimers.delete(peerId);
    peerRetryAttempts.delete(peerId);
    try {
      channel.send(P2P_MONITOR_CAPABILITIES);
    } catch (error) {
      console.warn("Could not send monitor capabilities:", error);
    }
    if (heartbeatIntervalId === null) {
      heartbeatIntervalId = setInterval(() => {
        for (const currentChannel of Object.values(dataChannels)) {
          if (currentChannel.readyState !== "open") continue;
          try {
            currentChannel.send(P2P_MONITOR_CAPABILITIES);
          } catch (error) {
            console.warn("Could not send monitor capabilities:", error);
          }
        }
      }, 20000);
    }
    console.log("Data channel open with peer:", peerId);
  };
  channel.onclose = () => {
    if (dataChannels[peerId] !== channel) return;
    peerReceiveLimits.delete(peerId);
    console.log("Data channel closed with peer:", peerId);
    recoverPeerTransport(peerId, peerConnections[peerId]);
  };
  channel.onmessage = (event) => {
    if (dataChannels[peerId] !== channel) return;
    let msgObj;
    try {
      if (typeof event.data !== 'string') {
        displayBinaryMessage(ClipCascadeBinary.decodeFrame(event.data))
          .catch(error => console.warn('Invalid binary clipboard', error));
        return;
      }
      msgObj = JSON.parse(event.data);
    } catch (e) {
      console.warn("Received invalid data from peer:", e);
      return;
    }
    if (msgObj && msgObj._cc_keepalive === true) {
      const capabilities = msgObj.capabilities;
      channel._ccBinary = capabilities?.version === 1 && Array.isArray(capabilities.transferFormats)
        && capabilities.transferFormats.includes("ccb1");
      if (capabilities?.version === 1 &&
          Object.prototype.hasOwnProperty.call(capabilities, "receiveLimitBytes")) {
        const limit = capabilities.receiveLimitBytes;
        if (limit === null || (Number.isSafeInteger(limit) && limit >= 0)) {
          peerReceiveLimits.set(peerId, limit);
        }
      }
      return;
    }
    displayIncomingMessage(msgObj);
  };
  if (channel.readyState === "open") channel.onopen();
}

function handleOffer(msg) {
  const fromPeerId = msg.fromPeerId;
  return runPeerOperation(fromPeerId, async () => {
    if (!monitoringRequested || !roomPeers.has(fromPeerId)) return;
    let pc = peerConnections[fromPeerId];
    // A recovery offer describes a fresh transport, not renegotiation of the old one.
    if (pc && !(pc.signalingState === "stable" &&
        !pc.remoteDescription && pc.connectionState === "new")) {
      disposePeerConnection(fromPeerId);
      pc = null;
    }
    if (!pc) {
      createPeerConnection(fromPeerId, false);
      pc = peerConnections[fromPeerId];
    }
    await pc.setRemoteDescription(new RTCSessionDescription(msg.offer));
    if (peerConnections[fromPeerId] !== pc) return;
    await flushPendingPeerIce(pc);
    if (peerConnections[fromPeerId] !== pc) return;
    const answer = await pc.createAnswer();
    if (peerConnections[fromPeerId] !== pc) return;
    await pc.setLocalDescription(answer);
    if (peerConnections[fromPeerId] === pc) {
      sendSignalingMessage({
        type: "ANSWER",
        fromPeerId: myPeerId,
        toPeerId: fromPeerId,
        answer: pc.localDescription,
      });
    }
  });
}

function handleAnswer(msg) {
  const fromPeerId = msg.fromPeerId;
  return runPeerOperation(fromPeerId, async () => {
    const pc = peerConnections[fromPeerId];
    if (!pc || pc.connectionState === "closed" || pc.connectionState === "failed") return;

    // Ignore delayed answers from an earlier negotiation.
    if (pc.signalingState !== "have-local-offer") {
      console.warn(
        `Ignoring unexpected ANSWER in signalingState= ${pc.signalingState}`
      );
      return;
    }
    await pc.setRemoteDescription(new RTCSessionDescription(msg.answer));
    if (peerConnections[fromPeerId] === pc) await flushPendingPeerIce(pc);
  });
}

function handleIceCandidateMsg(msg) {
  const fromPeerId = msg.fromPeerId;
  return runPeerOperation(fromPeerId, async () => {
    const pc = peerConnections[fromPeerId];
    if (!pc || pc.connectionState === "closed" || pc.connectionState === "failed") return;
    const candidate = new RTCIceCandidate(msg.candidate);
    if (!pc.remoteDescription) {
      const candidates = pendingPeerIce.get(pc) || [];
      if (candidates.length < 256) candidates.push(candidate);
      pendingPeerIce.set(pc, candidates);
    } else {
      await pc.addIceCandidate(candidate);
    }
  });
}

function sendSignalingMessage(payload) {
  if (
    p2pSignalingWebSocket &&
    p2pSignalingWebSocket.readyState === WebSocket.OPEN
  ) {
    p2pSignalingWebSocket.send(JSON.stringify(payload));
  }
}

function textClipboardMessage(textVal) {
  return {
    payload: textVal,
    type: "text",
    metadata: { contentSizeBytes: new TextEncoder().encode(textVal).length },
  };
}

async function sendTextToPeers(textVal) {
  const generation = ++clipboardSendGeneration;
  const recipients = Object.entries(dataChannels);
  const msg = textClipboardMessage(textVal);
  // Preserve the legacy P2P metadata contract as well as the new size field.
  Object.assign(msg.metadata, {
    id: typeof crypto !== "undefined" && typeof crypto.randomUUID === "function" ? crypto.randomUUID() :
      "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, c => {
        const r = Math.floor(Math.random() * 16);
        return (c === "x" ? r : (r & 3) | 8).toString(16);
      }),
    isFragmented: false,
    index: 0,
    totalFragments: 1,
    combinedRawPayloadSizeInBytes: msg.metadata.contentSizeBytes,
  });
  const strMsg = JSON.stringify(msg);
  const binaryRaw = await ClipCascadeBinary.encodeContent(textVal, "text");
  if (generation !== clipboardSendGeneration) return;
  let skipped = 0;
  for (const [pid, ch] of recipients) {
    if (generation !== clipboardSendGeneration) return;
    if (ch === dataChannels[pid] && ch.readyState === "open") {
      const limit = peerReceiveLimits.get(pid);
      if (Number.isSafeInteger(limit) && msg.metadata.contentSizeBytes > limit) {
        skipped++;
        continue;
      }
      try {
        if (ch._ccBinary) {
          const parts = ClipCascadeBinary.fragments(binaryRaw);
          for (let index = 0; index < parts.length; index++) {
            const frame = ClipCascadeBinary.encodeFrame(parts[index], 'text', {...msg.metadata,
              combinedRawPayloadSizeInBytes: binaryRaw.length, index, totalFragments: parts.length, isFragmented: parts.length > 1});
            const deadline = Date.now() + 30000;
            while (ch.bufferedAmount + frame.length > 1024 * 1024) {
              if (generation !== clipboardSendGeneration) return;
              if (ch.readyState !== 'open' || Date.now() > deadline) throw new Error('Data channel stalled');
              await new Promise(resolve => setTimeout(resolve, 20));
            }
            if (generation !== clipboardSendGeneration) return;
            if (ch !== dataChannels[pid] || ch.readyState !== 'open') break;
            ch.send(frame);
          }
        } else ch.send(strMsg);
      } catch (error) {
        console.error("Could not send text to peer:", pid, error);
      }
    }
  }
  if (skipped) {
    showStatusMessage(`Text skipped for ${skipped} peer(s): exceeds their receive limit.`, "warning");
  }
}

/* -----------------------------------------
             ========== COMMON MONITORING =========
         ----------------------------------------- */
function displayIncomingMessage(message) {
  // Peer keep-alives are connection traffic, not clipboard entries.
  if (message && message._cc_keepalive === true) return;

  const timestamp = new Date().toISOString().replace(/[-:.]/g, "");
  const filename = `${timestamp}.txt`;
  const payload = message.payload || "";
  const type = message.type || "text";

  const encodedText = base64EncodeUnicode(payload);
  let metadataText = "";

  if (message.metadata) {
    const metadataStr = JSON.stringify(message.metadata);
    metadataText = `, metadata:${metadataStr}`;
  }

  const row = $("<tr></tr>");
  row.append($("<td></td>").text(`{payload:${payload}, type:${type}${metadataText}}`));

  const buttonContainer = $("<div></div>").addClass("button-container");
  buttonContainer.append(
    $("<button></button>")
      .addClass("btn btn-primary download-btn")
      .text("Download")
      .on("click", function () {
        downloadFile(filename, encodedText, this);
      })
  );
  buttonContainer.append(
    $("<button></button>")
      .addClass("btn btn-default copy-btn")
      .text("Copy")
      .on("click", () => copyToClipboard(payload))
  );

  const actions = $("<td></td>").append(buttonContainer);
  actions.append(
    $("<div></div>")
      .addClass("download-status")
      .attr({ role: "status", "aria-live": "polite" })
  );
  row.append(actions);
  $(SELECTORS.conversationBody).append(row);
}

/* -----------------------------------------
            ===========  HEADER LINK HANDLERS  =====
            ----------------------------------------- */
function onChangeUsernameClick() {
  showChangeUsernameModal();
}

function showChangeUsernameError(message) {
  $(SELECTORS.changeUsernameError).text(message).show();
}

/*
 * The username is part of the sign-in credential (docs/LOGIN_FORMAT_2.md), so
 * a rename needs the password: the server checks the credential for the
 * current name and stores the one for the new name.
 */
async function onChangeUsernameSubmit(event) {
  event.preventDefault();

  const oldUsername = $(SELECTORS.user).text();
  const newUsername = $(SELECTORS.changeUsernameNew).val() || "";
  const password = $(SELECTORS.changeUsernameCurrent).val() || "";

  if (!validateUsername(newUsername)) {
    showChangeUsernameError("Username cannot be empty or start/end with whitespace.");
    return;
  }
  if (!password) {
    showChangeUsernameError("Your password is required.");
    return;
  }

  let currentPassword;
  let newPassword;
  try {
    currentPassword = await ClipCascadeLogin.deriveLoginCredential(oldUsername, password);
    newPassword = await ClipCascadeLogin.deriveLoginCredential(newUsername, password);
  } catch (error) {
    console.error("Failed to prepare the password:", error);
    showChangeUsernameError("This browser could not prepare the password. Try again.");
    return;
  }

  $.ajax({
    url: ENDPOINTS.adminUpdateUsername,
    method: "PUT",
    contentType: "application/json",
    data: JSON.stringify({ oldUsername, newUsername, currentPassword, newPassword }),
    success: () => {
      hideChangeUsernameModal();
      alert(
        "Username updated successfully. You will be logged out from all devices."
      );
      window.location.href = "/login?expired";
    },
    error: (err) => {
      console.error("Failed to update username:", err);
      showChangeUsernameError(
        (err && err.responseText) || "Unable to update your username."
      );
    },
  });
}

async function showDefaultPasswordWarning() {
  try {
    const status = await $.getJSON(ENDPOINTS.defaultPasswordStatus);
    document.getElementById("default-password-warning").hidden = !status.usingDefaultPassword;
    const dialog = document.getElementById("default-password-dialog");
    if (status.showPrompt && typeof dialog.showModal === "function") {
      dialog.showModal();
    }
  } catch (error) {
    console.error("Failed to check the default admin password:", error);
  }
}

function onChangePasswordClick() {
  showChangePasswordModal();
}

function showChangePasswordError(message) {
  $(SELECTORS.changePasswordError).text(message).show();
}

async function onChangePasswordSubmit(event) {
  event.preventDefault();

  const currentPassword = $(SELECTORS.changePasswordCurrent).val() || "";
  const newPassword = $(SELECTORS.changePasswordNew).val() || "";
  const confirmPassword = $(SELECTORS.changePasswordConfirm).val() || "";

  if (!currentPassword) {
    showChangePasswordError("Current password is required.");
    return;
  }
  if (!newPassword) {
    showChangePasswordError("New password cannot be empty.");
    return;
  }
  if (newPassword.length < 12) {
    showChangePasswordError("Password must be at least 12 characters long.");
    return;
  }
  if (newPassword !== confirmPassword) {
    showChangePasswordError("New password and confirmation do not match.");
    return;
  }

  // Sign-in format 2 (docs/LOGIN_FORMAT_2.md): credentials, not passwords.
  const username = $(SELECTORS.user).text();
  let hashedCurrentPassword;
  let hashedNewPassword;
  try {
    hashedCurrentPassword = await ClipCascadeLogin.deriveLoginCredential(username, currentPassword);
    hashedNewPassword = await ClipCascadeLogin.deriveLoginCredential(username, newPassword);
  } catch (error) {
    console.error("Failed to prepare the password:", error);
    showChangePasswordError("This browser could not prepare the password. Try again.");
    return;
  }

  $.ajax({
    url: ENDPOINTS.updatePassword,
    type: "PUT",
    contentType: "application/json",
    data: JSON.stringify({
      currentPassword: hashedCurrentPassword,
      newPassword: hashedNewPassword,
    }),
    success: (res) => {
      hideChangePasswordModal();
      alert(`${res}. Please sign in again.`);
      window.location.href = "/login?expired";
    },
    error: (err) => {
      const msg =
        (err && err.responseText) ||
        "Failed to update password. Check current password and try again.";
      showChangePasswordError(msg);
      console.error(err);
    },
  });
}

function onLogoutClick() {
  window.location.href = ENDPOINTS.logout;
}

function onLogoutAllDevicesClick() {
  logoutAllDevices(() => {
    window.location.href = "/login?expired";
  });
}

function logoutAllDevices(successCallback) {
  $.ajax({
    url: ENDPOINTS.logoutAllDevices,
    type: "DELETE",
    success: function () {
      if (typeof successCallback === "function") {
        successCallback();
      }
    },
    error: function (err) {
      console.error("Failed to log off from all devices:", err);
      alert("Failed to log off from all devices.");
    },
  });
}

/* -----------------------------------------
               ============  ADMIN LOGIC  =========
               ----------------------------------------- */
function loadAllUsers() {
  adminUsersTableController.reload();
}

/**
 * Make table columns drag-resizable. Switches the table to fixed layout,
 * locks each <th> at its current width, and adds a right-edge drag handle.
 */
function enableColumnResize(tableEl) {
  if (!tableEl || tableEl.dataset.resizableInit === "1") return;
  tableEl.dataset.resizableInit = "1";
  tableEl.classList.add("table-resizable");

  tableEl.querySelectorAll("thead th").forEach((th) => {
    if (!th.style.width) th.style.width = th.offsetWidth + "px";

    const handle = document.createElement("div");
    handle.className = "col-resizer";
    th.appendChild(handle);

    let startX = 0;
    let startW = 0;
    const onMove = (e) => {
      const dx = e.clientX - startX;
      th.style.width = Math.max(40, startW + dx) + "px";
    };
    const onUp = () => {
      document.removeEventListener("mousemove", onMove);
      document.removeEventListener("mouseup", onUp);
      document.body.style.userSelect = "";
    };
    handle.addEventListener("mousedown", (e) => {
      e.preventDefault();
      e.stopPropagation();
      startX = e.clientX;
      startW = th.offsetWidth;
      document.body.style.userSelect = "none";
      document.addEventListener("mousemove", onMove);
      document.addEventListener("mouseup", onUp);
    });
    handle.addEventListener("click", (e) => e.stopPropagation());
  });
}

/**
 * Admin Users table controller — server-driven sort/filter/paginate.
 * Built lazily on first reload so it can attach handlers once. State is
 * thin (no client-side rows cache) since the backend owns every query.
 */
const adminUsersTableController = (() => {
  const state = {
    initialized: false,
    content: [],
    totalElements: 0,
    totalPages: 1,
    page: 0, // 0-based to match backend
    pageSize: 10, // -1 means "All"
    sortKey: "username",
    sortDir: "asc",
    search: "",
    searchDebounce: null,
  };

  function reload() {
    init();
    const params = {
      page: state.page,
      size: state.pageSize,
      sort: state.sortKey,
      direction: state.sortDir,
      search: state.search,
    };
    return $.ajax({
      url: ENDPOINTS.adminUsersPage,
      method: "GET",
      data: params,
    })
      .done((data) => {
        state.content = Array.isArray(data.content) ? data.content : [];
        state.totalElements =
          typeof data.totalElements === "number"
            ? data.totalElements
            : state.content.length;
        state.totalPages =
          typeof data.totalPages === "number" && data.totalPages > 0
            ? data.totalPages
            : 1;
        if (typeof data.page === "number") state.page = data.page;
        render();
      })
      .fail((err) => {
        alert("Failed to load users");
        console.error(err);
      });
  }

  function render() {
    const tbody = $(SELECTORS.usersTableBody);
    tbody.empty();

    state.content.forEach((user) => {
      const row = $("<tr></tr>");
      row.append($("<td></td>").text(user.username));
      row.append($("<td></td>").text(user.enabled ? "Enabled" : "Disabled"));

      const actionTd = $("<td></td>");
      const editBtn = $("<button class='btn btn-primary btn-sm'>Edit</button>");
      editBtn.click(() => showEditUserModal(user));

      const deleteBtn = $(
        "<button class='btn btn-danger btn-sm' style='margin-left:5px;'>Delete</button>"
      );
      deleteBtn.click(() => deleteUser(user.username));

      const revokeBtn = $("<button class='btn btn-warning btn-sm' style='margin-left:5px;'>Revoke sessions</button>");
      revokeBtn.click(() => {
        if (!confirm(`Revoke all sessions for '${user.username}'?`)) return;
        logoutUserFromAllDevices(user.username, () => {
          if (user.username === $(SELECTORS.user).text()) window.location.href = "/login?expired";
          else alert(`Sessions revoked for '${user.username}'.`);
        });
      });
      actionTd.append(editBtn).append(revokeBtn).append(deleteBtn);
      row.append(actionTd);
      tbody.append(row);
    });

    // Header sort indicators
    $(SELECTORS.usersTable + " thead th[data-key]").each(function () {
      const $th = $(this);
      $th.removeClass("sort-asc sort-desc");
      if ($th.data("key") === state.sortKey) {
        $th.addClass(state.sortDir === "asc" ? "sort-asc" : "sort-desc");
      }
    });

    // Pager
    const $pager = $(SELECTORS.adminUsersPager);
    $pager.empty();
    const total = state.totalElements;
    const usingAll = state.pageSize <= 0;
    const lo =
      total === 0 ? 0 : usingAll ? 1 : state.page * state.pageSize + 1;
    const hi = usingAll
      ? total
      : Math.min((state.page + 1) * state.pageSize, total);

    const $prev = $(
      "<button class='btn btn-default btn-sm'>Prev</button>"
    ).prop("disabled", usingAll || state.page <= 0);
    $prev.click(() => {
      state.page = Math.max(0, state.page - 1);
      reload();
    });

    const $pageLabel = $("<span class='page-info'></span>").text(
      `Page ${state.page + 1} / ${state.totalPages}`
    );

    const $next = $(
      "<button class='btn btn-default btn-sm'>Next</button>"
    ).prop("disabled", usingAll || state.page >= state.totalPages - 1);
    $next.click(() => {
      state.page = Math.min(state.totalPages - 1, state.page + 1);
      reload();
    });

    const $size = $("<select class='form-control'></select>").css({
      display: "inline-block",
      width: "auto",
    });
    const pageSizeOptions = [
      { value: 10, label: "10 / page" },
      { value: 25, label: "25 / page" },
      { value: 50, label: "50 / page" },
      { value: 100, label: "100 / page" },
      { value: -1, label: "All" },
    ];
    pageSizeOptions.forEach(({ value, label }) => {
      $size.append(
        $("<option></option>")
          .val(value)
          .text(label)
          .prop("selected", value === state.pageSize)
      );
    });
    $size.change(function () {
      state.pageSize = Number($(this).val());
      state.page = 0;
      reload();
    });

    const $info = $("<span class='page-info'></span>").text(
      `${lo}-${hi} of ${total}`
    );

    $pager
      .append($prev)
      .append($pageLabel)
      .append($next)
      .append($size)
      .append($info);
  }

  function init() {
    if (state.initialized) return;
    state.initialized = true;

    enableColumnResize(document.querySelector(SELECTORS.usersTable));

    // Header click → toggle sort + reload from backend
    $(SELECTORS.usersTable + " thead th.sortable").on("click", function () {
      const key = $(this).data("key");
      if (!key) return;
      if (state.sortKey === key) {
        state.sortDir = state.sortDir === "asc" ? "desc" : "asc";
      } else {
        state.sortKey = key;
        state.sortDir = "asc";
      }
      state.page = 0;
      reload();
    });

    // Search input (debounced) → reload from backend
    $(SELECTORS.adminUsersSearch).on("input", function () {
      state.search = $(this).val();
      state.page = 0;
      clearTimeout(state.searchDebounce);
      state.searchDebounce = setTimeout(reload, 250);
    });
  }

  return {
    reload,
  };
})();

function deleteUser(username) {
  if (!confirm(`Are you sure you want to delete user '${username}'?`)) {
    return;
  }

  $.ajax({
    url: ENDPOINTS.adminDeleteUser,
    method: "DELETE",
    contentType: "application/json",
    data: JSON.stringify({ username }),
    success: (res) => {
      alert(res);
      loadAllUsers();
    },
    error: (err) => {
      alert("Failed to delete user");
      console.error(err);
    },
  });
}

function revokeAllUserSessions() {
  if (!confirm("Revoke sessions for every user? This also logs you out.")) return;
  $.ajax({
    url: ENDPOINTS.adminLogoutAllSessions,
    method: "DELETE",
    success: () => { window.location.href = "/login?expired"; },
    error: () => alert("Failed to revoke all sessions."),
  });
}

function logoutUserFromAllDevices(username, successCallback) {
  $.ajax({
    url: ENDPOINTS.adminLogoutUserSession,
    method: "DELETE",
    contentType: "application/json",
    data: JSON.stringify({ username }),
    success: function () {
      if (typeof successCallback === "function") {
        successCallback();
      }
    },
    error: function (err) {
      alert("Failed to log out user from all devices");
      console.error(err);
    },
  });
}

// Add User Modal
async function onAddUserSubmit(e) {
  e.preventDefault();

  const username = $(SELECTORS.addUsernameInput).val();
  if (!validateUsername(username)) {
    alert("Username cannot start or end with whitespace.");
    return;
  }

  const rawPassword = $(SELECTORS.addPasswordInput).val();
  const enabled = $(SELECTORS.addEnabledSelect).val() === "true";
  let hashedPassword;
  try {
    // Sign-in format 2 (docs/LOGIN_FORMAT_2.md): the credential, not the password.
    hashedPassword = await ClipCascadeLogin.deriveLoginCredential(username, rawPassword);
  } catch (error) {
    console.error("Failed to prepare the password:", error);
    alert("This browser could not prepare the password. Try again.");
    return;
  }

  const payload = { username, password: hashedPassword, role: "USER", enabled };

  $.ajax({
    url: ENDPOINTS.adminRegisterUser,
    method: "POST",
    contentType: "application/json",
    data: JSON.stringify(payload),
    success: (res) => {
      alert(res);
      hideModal(SELECTORS.addUserModal);
      $(SELECTORS.addUserForm)[0].reset();
      loadAllUsers();
    },
    error: (err) => {
      alert("Failed to register user");
      console.error(err);
    },
  });
}

// Edit User Modal
function showEditUserModal(user) {
  $(SELECTORS.editUserOldUsername).val(user.username);
  $(SELECTORS.editUserNewUsername).val("");
  $(SELECTORS.editUserNewPassword).val("");
  $(SELECTORS.editUserEnabled).val(user.enabled ? "true" : "false");

  showModal(SELECTORS.editUserModal);
}

/*
 * The username is part of the sign-in credential (docs/LOGIN_FORMAT_2.md):
 * a new password is stored for the username it will be used with, and a
 * rename always comes with a new password.
 */
async function onEditUserSubmit(e) {
  e.preventDefault();

  const newUsername = $(SELECTORS.editUserNewUsername).val();
  const oldUsername = $(SELECTORS.editUserOldUsername).val();
  const rawNewPassword = $(SELECTORS.editUserNewPassword).val();
  const enabled = $(SELECTORS.editUserEnabled).val() === "true";
  const renaming = validateUsername(newUsername);

  if (renaming && !rawNewPassword) {
    alert(
      "Renaming a user needs a new password as well: the password is tied to the username."
    );
    return;
  }

  let newCredential = null;
  if (rawNewPassword) {
    try {
      newCredential = await ClipCascadeLogin.deriveLoginCredential(
        renaming ? newUsername : oldUsername,
        rawNewPassword
      );
    } catch (error) {
      console.error("Failed to prepare the password:", error);
      alert("This browser could not prepare the password. Try again.");
      return;
    }
  }

  // 1) Log off any existing sessions
  logoutUserFromAllDevices(oldUsername, () => {
    // 2) Update user password if provided (a rename stores it in step 4)
    let passwordUpdatePromise = Promise.resolve();
    if (newCredential && !renaming) {
      passwordUpdatePromise = $.ajax({
        url: ENDPOINTS.adminUpdateUserPassword,
        method: "PUT",
        contentType: "application/json",
        data: JSON.stringify({
          username: oldUsername,
          newPassword: newCredential,
        }),
      });
    }

    passwordUpdatePromise
      .then(() => {
        // 3) Toggle user status (enable/disable)
        return $.ajax({
          url: ENDPOINTS.adminToggleUserStatus,
          method: "PUT",
          contentType: "application/json",
          data: JSON.stringify({
            username: oldUsername,
            enabled,
          }),
        });
      })
      .then(() => {
        // 4) Update the username if provided, with the password for the new name
        if (renaming) {
          return $.ajax({
            url: ENDPOINTS.adminUpdateUsername,
            method: "PUT",
            contentType: "application/json",
            data: JSON.stringify({
              oldUsername,
              newUsername,
              newPassword: newCredential,
            }),
          });
        }
      })
      .then(() => {
        alert("User updated successfully.");
        hideModal(SELECTORS.editUserModal);
        $(SELECTORS.editUserForm)[0].reset();
        loadAllUsers();
      })
      .catch((err) => {
        alert("Failed to update user. Check console for details.");
        console.error(err);
      });
  });
}
