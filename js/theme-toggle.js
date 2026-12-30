/*
 * Apartamentando — comportamento do seletor de tema (sol/lua).
 * Compartilhado por todas as páginas públicas. Depende de:
 *   - um <button class="theme-toggle" aria-pressed="..."> no cabeçalho,
 *     contendo um <svg class="icon-sun"> e um <svg class="icon-moon">;
 *   - o script inline de inicialização (ver cada <head>), que já aplicou
 *     data-theme no <html> antes da primeira pintura, lendo o mesmo
 *     localStorage["apto-theme"] usado aqui.
 */
(function () {
  "use strict";
  var STORAGE_KEY = "apto-theme";
  var root = document.documentElement;

  function currentTheme() {
    return root.getAttribute("data-theme") === "dark" ? "dark" : "light";
  }

  function applyTheme(theme, button) {
    root.setAttribute("data-theme", theme);
    try { window.localStorage.setItem(STORAGE_KEY, theme); } catch (e) { /* ignora: modo privado etc. */ }
    if (button) {
      var isDark = theme === "dark";
      button.setAttribute("aria-pressed", String(isDark));
      button.setAttribute(
        "aria-label",
        isDark ? "Ativar tema claro" : "Ativar tema escuro"
      );
    }
  }

  function init() {
    var buttons = document.querySelectorAll(".theme-toggle");
    if (!buttons.length) return;
    buttons.forEach(function (button) {
      var theme = currentTheme();
      button.setAttribute("aria-pressed", String(theme === "dark"));
      button.setAttribute(
        "aria-label",
        theme === "dark" ? "Ativar tema claro" : "Ativar tema escuro"
      );
      button.addEventListener("click", function () {
        var next = currentTheme() === "dark" ? "light" : "dark";
        applyTheme(next, button);
        // Mantém os demais botões (se houver mais de um na página) em sincronia.
        buttons.forEach(function (other) {
          if (other !== button) {
            other.setAttribute("aria-pressed", String(next === "dark"));
            other.setAttribute(
              "aria-label",
              next === "dark" ? "Ativar tema claro" : "Ativar tema escuro"
            );
          }
        });
      });
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
