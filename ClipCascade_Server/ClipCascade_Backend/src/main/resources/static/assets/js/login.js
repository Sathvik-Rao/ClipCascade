document.addEventListener("DOMContentLoaded", function () {
  const loginForm = document.getElementById("loginForm");
  const passwordField = document.getElementById("password");
  if (!loginForm || !passwordField || typeof sha3_512 !== "function") {
    return;
  }

  // Hash only the submitted form data, so the visible field keeps the entered
  // password for password managers while the server still receives SHA3-512.
  loginForm.addEventListener("formdata", function (event) {
    event.formData.set("password", sha3_512(passwordField.value));
  });
});
