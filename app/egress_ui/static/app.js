// Progressive enhancement only: every action also works without JavaScript.
(function () {
  "use strict";

  // Confirm before disruptive actions.
  document.querySelectorAll("form[data-confirm]").forEach(function (form) {
    form.addEventListener("submit", function (e) {
      if (!window.confirm(form.dataset.confirm)) e.preventDefault();
    });
  });

  // Toast for second-release controls that are not wired yet.
  var toast = document.getElementById("toast"), timer;
  document.querySelectorAll("[data-r2]").forEach(function (el) {
    el.addEventListener("click", function (e) {
      e.preventDefault();
      toast.textContent = "Второй релиз: действие пока не подключено.";
      toast.hidden = false;
      clearTimeout(timer);
      timer = setTimeout(function () { toast.hidden = true; }, 2600);
    });
  });

  // Live label for the fail-open switch.
  document.querySelectorAll(".switch-label").forEach(function (label) {
    var input = label.querySelector("input"), text = label.querySelector("[data-on]");
    if (!input || !text) return;
    input.addEventListener("change", function () {
      text.textContent = input.checked ? text.dataset.on : text.dataset.off;
    });
  });

  // Instant client-side filter for the domain search (the form still submits to the server).
  document.querySelectorAll("input[data-filter]").forEach(function (input) {
    var rows = document.querySelectorAll(input.dataset.filter + " tr[data-name]");
    input.addEventListener("input", function () {
      var q = input.value.trim().toLowerCase();
      rows.forEach(function (row) { row.hidden = q && row.dataset.name.indexOf(q) === -1; });
    });
  });

  // "Добавить домен" focuses the input; "Пин" in the table scrolls to the pin panel.
  document.querySelectorAll("[data-focus]").forEach(function (el) {
    el.addEventListener("click", function () {
      var target = document.getElementById(el.dataset.focus);
      if (target) setTimeout(function () { target.focus(); }, 0);
    });
  });
  document.querySelectorAll("[data-pin]").forEach(function (el) {
    el.addEventListener("click", function () {
      var reason = document.querySelector("#pin input[name=reason]");
      if (reason) setTimeout(function () { reason.focus(); }, 0);
    });
  });
})();
