// Progressive enhancement only: polling an approval and copying the code. Pages work without it.
(function () {
  "use strict";
  var poll = document.querySelector("[data-poll]");
  if (poll) {
    var url = poll.getAttribute("data-poll");
    var status = document.getElementById("poll-status");
    var tries = 0;
    var tick = function () {
      tries += 1;
      fetch(url, { headers: { Accept: "application/json" }, credentials: "same-origin", cache: "no-store" })
        .then(function (r) { return r.json(); })
        .then(function (j) {
          if (j.done) { window.location.reload(); return; }
          if (tries < 300) { window.setTimeout(tick, 3000); }
        })
        .catch(function () {
          if (status) { status.textContent = "Sin conexión. Reintentando…"; }
          if (tries < 300) { window.setTimeout(tick, 6000); }
        });
    };
    window.setTimeout(tick, 3000);
  }
  var copy = document.querySelector("[data-copy]");
  if (copy && navigator.clipboard) {
    copy.hidden = false;
    copy.addEventListener("click", function () {
      navigator.clipboard.writeText(copy.getAttribute("data-copy")).then(function () {
        var ok = document.querySelector(".copy-ok");
        if (ok) { ok.textContent = copy.getAttribute("data-copied") || "Copiado. Pégalo en tu chat."; }
        copy.textContent = "Copiado";
      });
    });
  }
})();
