(() => {
  const API = "https://f-rum-bot.onrender.com";
  const status = document.getElementById("status");
  const webApp = window.Telegram && window.Telegram.WebApp;
  const showError = (message) => {
    status.classList.add("error");
    status.textContent = message;
  };
  if (!webApp || !webApp.initData) {
    showError("Откройте эту страницу через Telegram Mini App, а не в обычном браузере.");
    return;
  }
  webApp.ready();
  webApp.expand();
  status.innerHTML = '<span class="mini-spinner"></span>Подтверждаем аккаунт и проверяем права…';
  fetch(API + "/api/auth/telegram-webapp", {
    method: "POST",
    credentials: "include",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({init_data: webApp.initData})
  }).then(async response => {
    let result = {};
    try { result = await response.json(); } catch {}
    if (!response.ok) throw new Error(result.error || "Не удалось выполнить вход.");
    status.textContent = "Доступ подтверждён. Открываем панель…";
    window.location.replace("/index.html?miniapp=1");
  }).catch(error => showError(error.message || "Ошибка авторизации. Попробуйте открыть Mini App заново."));
})();
