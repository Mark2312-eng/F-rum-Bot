(() => {
  const API = "https://f-rum-bot.onrender.com";
  const status = document.getElementById("status");
  const staffEntry = document.getElementById("staff-entry");
  const webApp = window.Telegram && window.Telegram.WebApp;

  if (!webApp || !webApp.initData) {
    status.textContent = "Откройте Mini App из Telegram, чтобы проверить наличие служебного доступа. Публичные разделы доступны без входа.";
    return;
  }

  webApp.ready();
  webApp.expand();
  fetch(API + "/api/auth/telegram-webapp", {
    method: "POST",
    credentials: "include",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({init_data: webApp.initData})
  }).then(async response => {
    if (response.ok) {
      staffEntry.classList.add("visible");
      status.textContent = "Telegram подтверждён. Для вашего аккаунта доступны публичные разделы и служебный вход.";
      return;
    }
    if (response.status === 403) {
      status.textContent = "Вы вошли как пользователь. Доступны публичные разделы Mini App.";
      return;
    }
    if (response.status === 401) {
      status.textContent = "Не удалось подтвердить запуск Telegram. Закройте и снова откройте Mini App.";
      return;
    }
    status.textContent = "Публичные разделы доступны. Проверка служебного доступа временно не удалась.";
  }).catch(() => {
    status.textContent = "Публичные разделы доступны. Не удалось проверить служебный доступ.";
  });
})();
