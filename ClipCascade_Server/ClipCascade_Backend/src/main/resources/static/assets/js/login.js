/*
 * Signs in with format 2 (docs/LOGIN_FORMAT_2.md): the page sends the
 * credential derived from the username and password, never the password
 * itself. An account the server still stores in format 1 is moved on this
 * sign-in: the server answers 409, and the request is sent once more with the
 * format 1 value of the same password.
 *
 * The visible password field keeps what was typed, so password managers still
 * see the password.
 */
document.addEventListener("DOMContentLoaded", function () {
  const loginForm = document.getElementById("loginForm");
  const usernameField = document.getElementById("username");
  const passwordField = document.getElementById("password");
  const submitButton = loginForm && loginForm.querySelector('button[type="submit"]');
  const login = window.ClipCascadeLogin;
  if (!loginForm || !usernameField || !passwordField || !submitButton || !login) {
    return;
  }

  const message = document.createElement("div");
  message.className = "alert alert-danger";
  message.setAttribute("role", "alert");
  message.hidden = true;
  loginForm.insertBefore(message, submitButton);

  function showMessage(text) {
    message.textContent = text;
    message.hidden = false;
  }

  function post(fields) {
    return fetch(loginForm.action, {
      method: "POST",
      body: new URLSearchParams(fields),
      credentials: "same-origin",
      redirect: "follow",
    });
  }

  async function asksForUpgrade(response) {
    if (response.status !== 409) {
      return false;
    }
    try {
      const body = await response.clone().json();
      return body && body.error === "login_upgrade_required";
    } catch (error) {
      return false;
    }
  }

  let busy = false;
  loginForm.addEventListener("submit", async function (event) {
    event.preventDefault();
    if (busy) {
      return;
    }
    busy = true;
    const label = submitButton.textContent;
    submitButton.disabled = true;
    submitButton.textContent = "Signing in…";
    message.hidden = true;
    let leaving = false;

    try {
      const username = usernameField.value;
      const password = passwordField.value;
      const csrf = loginForm.querySelector('input[name="_csrf"]');
      const fields = new URLSearchParams();
      fields.set("username", username);
      fields.set("password", await login.deriveLoginCredential(username, password));
      fields.set("login_format", login.LOGIN_FORMAT);
      if (csrf) {
        fields.set("_csrf", csrf.value);
      }

      let response = await post(fields);
      if (await asksForUpgrade(response)) {
        fields.set("legacy_password", login.legacyLoginCredential(password));
        response = await post(fields);
      }

      if (response.redirected || response.ok) {
        // Success ends on the home page, a refused sign-in on /login?error.
        leaving = true;
        window.location.assign(response.url);
        return;
      }
      const text = (await response.text()).trim();
      showMessage(text && response.status !== 409
        ? text
        : "Sign-in failed (HTTP " + response.status + "). Reload the page and try again.");
    } catch (error) {
      console.error("Sign-in failed:", error);
      showMessage("Could not reach the server. Check the connection and try again.");
    } finally {
      busy = false;
      if (!leaving) {
        submitButton.disabled = false;
        submitButton.textContent = label;
      }
    }
  });
});
