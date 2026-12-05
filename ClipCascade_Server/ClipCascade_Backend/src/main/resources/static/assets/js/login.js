document.addEventListener("DOMContentLoaded", function () {
  const loginForm = document.getElementById("loginForm");
  const passwordField = document.getElementById("password");
  if (!loginForm || !passwordField || typeof sha3_512 !== "function") {
    return;
  }

  if (typeof FormDataEvent === "function") {
    // Hash only the submitted form data, so the visible field keeps the
    // entered password for password managers while the server still
    // receives SHA3-512.
    loginForm.addEventListener("formdata", function (event) {
      event.formData.set("password", sha3_512(passwordField.value));
    });
    return;
  }

  // Browsers without the formdata event (Safari before 15.4) would otherwise
  // submit the raw password, which the server rejects.
  loginForm.addEventListener("submit", function () {
    passwordField.value = sha3_512(passwordField.value);
  });
});
