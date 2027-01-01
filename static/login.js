const form = document.getElementById("login-form");
const button = document.getElementById("submit");
const error = document.getElementById("error");

form.addEventListener("submit", async (e) => {
  e.preventDefault();
  button.disabled = true;
  error.textContent = "";
  try {
    const res = await fetch("api/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password: document.getElementById("password").value }),
    });
    if (res.ok) {
      location.reload();
      return;
    }
    const body = await res.json().catch(() => ({}));
    error.textContent = typeof body.detail === "string" ? body.detail : `登录失败 (HTTP ${res.status})`;
  } catch (_) {
    error.textContent = "无法连接服务器，请检查网络";
  }
  button.disabled = false;
});
