// Shows the "could not load" notice when a script or stylesheet fails.
// Kept in its own file so the page CSP can forbid inline scripts.
window.addEventListener(
  "error",
  function (event) {
    var asset = event.target;
    if (
      asset instanceof HTMLScriptElement ||
      (asset instanceof HTMLLinkElement && asset.rel === "stylesheet")
    ) {
      var showRetry = function () {
        var el = document.getElementById("load-error");
        if (el) el.hidden = false;
      };
      if (document.body) showRetry();
      else document.addEventListener("DOMContentLoaded", showRetry);
    }
  },
  true,
);
