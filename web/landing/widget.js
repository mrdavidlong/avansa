(function () {
  var s = document.currentScript;
  var businessId = s.getAttribute("data-business-id");
  var widgetUrl = s.getAttribute("data-widget-url") || "https://app.avansa.ai";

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
