(function () {
  var s = document.currentScript;
  var businessId = s.getAttribute("data-business-id");
  // Auto-pick the widget host based on the page we're embedded on so the
  // same markup works for `python -m http.server` and prod. Mirrors the
  // isLocal pattern used for assistant IDs / phone numbers elsewhere.
  // An explicit data-widget-url always wins.
  var isLocal = location.hostname === "localhost" || location.hostname === "127.0.0.1";
  var widgetUrl =
    s.getAttribute("data-widget-url") ||
    (isLocal ? "http://localhost:3000" : "https://app.avansa.ai");

  var iframe = document.createElement("iframe");
  iframe.src = widgetUrl + "/widget?businessId=" + encodeURIComponent(businessId);
  iframe.style.cssText =
    "position:fixed;bottom:0;right:0;width:420px;height:620px;" +
    "border:none;z-index:2147483647;background:transparent;pointer-events:none;";
  iframe.setAttribute("allowtransparency", "true");
  iframe.setAttribute("title", "Avansa chat widget");
  document.body.appendChild(iframe);

  iframe.onload = function () {
    iframe.style.pointerEvents = "auto";
  };
})();
