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
    (isLocal ? "http://localhost:3000" : "https://frontoffice.avansa.ai");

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

  // The widget can be resized by the user (drag the panel's top-left corner).
  // It asks us to grow/shrink the iframe so the panel is never clipped, while
  // we keep it no smaller than the default footprint and no larger than the
  // viewport (so it doesn't block the host page more than necessary). After
  // sizing we report the granted size back so the widget can clamp its panel.
  var MIN_W = 420;
  var MIN_H = 620;
  // Footprint while the panel is closed: the 52px launcher bubble plus its 20px
  // margins and a little shadow room. Keeping the full panel-sized iframe here
  // would swallow clicks on the host page's bottom-right corner.
  var CLOSED_W = 96;
  var CLOSED_H = 96;
  var widgetOpen = true; // the widget auto-opens on load

  function setClosedSize() {
    iframe.style.width = CLOSED_W + "px";
    iframe.style.height = CLOSED_H + "px";
  }

  function clampIframe(w, h) {
    var gw = Math.max(MIN_W, Math.min(w, window.innerWidth));
    var gh = Math.max(MIN_H, Math.min(h, window.innerHeight));
    iframe.style.width = gw + "px";
    iframe.style.height = gh + "px";
    if (iframe.contentWindow) {
      iframe.contentWindow.postMessage(
        { source: "avansa-widget-host", type: "bounds", width: gw, height: gh },
        "*",
      );
    }
  }

  window.addEventListener("message", function (e) {
    if (e.source !== iframe.contentWindow) return;
    var d = e.data;
    if (!d || d.source !== "avansa-widget" || d.type !== "resize") return;
    // Older widget builds omit `open`; treat that as open (the previous behavior).
    widgetOpen = d.open !== false;
    if (widgetOpen) {
      clampIframe(d.width, d.height);
    } else {
      setClosedSize();
    }
  });

  // Re-clamp to the viewport if the host window shrinks below the iframe.
  window.addEventListener("resize", function () {
    if (!widgetOpen) return;
    clampIframe(
      parseInt(iframe.style.width, 10) || MIN_W,
      parseInt(iframe.style.height, 10) || MIN_H,
    );
  });

  // Page-level control so host pages can wire their own buttons, e.g.
  // onclick="window.__avansaChat.open()".
  function sendCommand(type) {
    if (iframe.contentWindow) {
      iframe.contentWindow.postMessage({ source: "avansa-widget-host", type: type }, "*");
    }
  }
  window.__avansaChat = {
    open: function () { sendCommand("open"); },
    close: function () { sendCommand("close"); },
  };
})();
