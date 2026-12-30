/*
 * Apartamentando — comportamento do seletor de tema (sol/lua).
 * Compartilhado por todas as páginas públicas. Depende de:
 *   - um <button class="theme-toggle" aria-pressed="..." aria-label="Alternar
 *     entre tema claro e escuro"> no cabeçalho, contendo um
 *     <svg class="icon-sun"> e um <svg class="icon-moon">;
 *   - o script inline de inicialização (ver cada <head>), que já aplicou
 *     data-theme no <html> antes da primeira pintura, lendo o mesmo
 *     localStorage["apto-theme"] usado aqui.
 *
 * Nome acessível: o aria-label do botão é fixo ("Alternar entre tema claro e
 * escuro") e não muda a cada clique — só o aria-pressed reflete o estado
 * atual (true = tema escuro ativo). Isso evita o padrão redundante/confuso
 * de alternar o texto do rótulo ao mesmo tempo em que aria-pressed também
 * muda, que pode fazer leitores de tela anunciarem frases contraditórias
 * (ex.: "Ativar tema claro, pressionado").
 */
(function () {
  "use strict";
  var STORAGE_KEY = "apto-theme";
  var root = document.documentElement;

  function currentTheme() {
    return root.getAttribute("data-theme") === "dark" ? "dark" : "light";
  }

  function syncButton(button, theme) {
    button.setAttribute("aria-pressed", String(theme === "dark"));
  }

  function applyTheme(theme, buttons) {
    root.setAttribute("data-theme", theme);
    try { window.localStorage.setItem(STORAGE_KEY, theme); } catch (e) { /* ignora: modo privado etc. */ }
    buttons.forEach(function (button) {
      syncButton(button, theme);
    });
  }

  function init() {
    var buttons = document.querySelectorAll(".theme-toggle");
    if (!buttons.length) return;
    var buttonList = Array.prototype.slice.call(buttons);

    buttonList.forEach(function (button) {
      syncButton(button, currentTheme());
      button.addEventListener("click", function () {
        var next = currentTheme() === "dark" ? "light" : "dark";
        applyTheme(next, buttonList);
      });
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
