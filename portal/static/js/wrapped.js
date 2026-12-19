/* AF Wrapped: one card at a time. Arrow keys, the Back/Next buttons, the
   progress bins or a horizontal swipe move through the story. Without this
   script the cards simply stack, so nothing here is required to read them. */
(function () {
  var stage = document.querySelector(".wr-stage");
  if (!stage) return;
  var cards = Array.prototype.slice.call(stage.querySelectorAll(".wr-card"));
  var bins = Array.prototype.slice.call(
    stage.querySelectorAll(".wr-progress button"),
  );
  var back = stage.querySelector('[data-step="-1"]');
  var next = stage.querySelector('[data-step="1"]');
  var count = stage.querySelector(".wr-count");
  var calm = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  var current = -1;
  stage.classList.add("wr-js");

  /* Every bold number counts up each time its card is shown. */
  function countUp(el) {
    if (calm) return;
    if (!el.dataset.final) el.dataset.final = el.textContent;
    var final = el.dataset.final;
    var match = /^([^\d]*)([\d,]+(?:\.\d+)?)(.*)$/.exec(final);
    if (!match) return;
    var target = parseFloat(match[2].replace(/,/g, ""));
    if (!isFinite(target) || target < 10) return;
    var decimals = (match[2].split(".")[1] || "").length;
    var run = (el._run =
      (el._run || 0) + 1); /* a newer run cancels an older one */
    var start = performance.now();
    function frame(now) {
      if (el._run !== run) return;
      var t = Math.min(1, (now - start) / 900);
      var eased = 1 - Math.pow(1 - t, 3);
      el.textContent =
        match[1] +
        (target * eased).toLocaleString("en-US", {
          minimumFractionDigits: decimals,
          maximumFractionDigits: decimals,
        }) +
        match[3];
      if (t < 1) requestAnimationFrame(frame);
      else el.textContent = final;
    }
    requestAnimationFrame(frame);
  }

  function show(i, focus) {
    i = Math.max(0, Math.min(cards.length - 1, i));
    if (i === current) return;
    current = i;
    cards.forEach(function (card, k) {
      card.hidden = k !== i;
    });
    bins.forEach(function (bin, k) {
      bin.classList.toggle("wr-seen", k < i);
      if (k === i) bin.setAttribute("aria-current", "true");
      else bin.removeAttribute("aria-current");
    });
    back.disabled = i === 0;
    next.disabled = i === cards.length - 1;
    count.textContent = i + 1 + " / " + cards.length;
    Array.prototype.forEach.call(
      cards[i].querySelectorAll(".wr-text b"),
      countUp,
    );
    cards.forEach(function (card) {
      card.classList.remove("wr-live");
      var how = card.querySelector(".wr-how");
      if (how) how.open = false;
    });
    void cards[i].offsetWidth; /* restart the figure animations */
    cards[i].classList.add("wr-live");
    if (focus) cards[i].focus({ preventScroll: true });
    try {
      history.replaceState(null, "", "#" + (i + 1));
    } catch (e) {
      /* file:// previews */
    }
  }

  /* Sharing: each card carries its own text and a self-contained SVG, which
     is drawn to a canvas to make a PNG. Nothing leaves the browser. */
  function cardPng(card) {
    var svg = card.querySelector(".wr-share-svg").textContent;
    var url = URL.createObjectURL(new Blob([svg], { type: "image/svg+xml" }));
    return new Promise(function (resolve, reject) {
      var img = new Image();
      img.onload = function () {
        var canvas = document.createElement("canvas");
        canvas.width = 2400;
        canvas.height = 1260;
        canvas.getContext("2d").drawImage(img, 0, 0, 2400, 1260);
        URL.revokeObjectURL(url);
        canvas.toBlob(function (blob) {
          if (blob) resolve(blob);
          else reject(new Error("no image"));
        }, "image/png");
      };
      img.onerror = reject;
      img.src = url;
    });
  }
  function download(blob, name) {
    var a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = name;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(function () {
      URL.revokeObjectURL(a.href);
    }, 1000);
  }
  function share(card, kind) {
    var said = card.querySelector(".wr-said");
    var name = "af-wrapped-" + (cards.indexOf(card) + 1) + ".png";
    function done(msg) {
      said.textContent = msg;
      setTimeout(function () {
        said.textContent = "";
      }, 2500);
    }
    if (kind === "text") {
      var text = card.querySelector(".wr-share").getAttribute("data-text");
      navigator.clipboard.writeText(text).then(
        function () {
          done("Copied");
        },
        function () {
          done("Copy failed");
        },
      );
      return;
    }
    cardPng(card).then(
      function (blob) {
        if (kind === "copy" && navigator.clipboard && window.ClipboardItem) {
          navigator.clipboard
            .write([new ClipboardItem({ "image/png": blob })])
            .then(
              function () {
                done("Copied");
              },
              function () {
                download(blob, name);
                done("Saved");
              },
            );
        } else {
          download(blob, name);
          done("Saved");
        }
      },
      function () {
        done("Image failed");
      },
    );
  }
  Array.prototype.forEach.call(
    stage.querySelectorAll(".wr-share"),
    function (el) {
      el.hidden = false;
    },
  );

  stage.addEventListener("click", function (ev) {
    var go = ev.target.closest("[data-go]");
    var step = ev.target.closest("[data-step]");
    var sh = ev.target.closest("[data-share]");
    if (go) show(Number(go.getAttribute("data-go")), true);
    else if (step) show(current + Number(step.getAttribute("data-step")), true);
    else if (sh) share(sh.closest(".wr-card"), sh.getAttribute("data-share"));
  });
  document.addEventListener("keydown", function (ev) {
    if (ev.altKey || ev.ctrlKey || ev.metaKey) return;
    if (/^(INPUT|TEXTAREA|SELECT)$/.test(ev.target.tagName)) return;
    if (ev.key === "ArrowRight") show(current + 1, true);
    else if (ev.key === "ArrowLeft") show(current - 1, true);
  });
  var x0 = null;
  stage.addEventListener(
    "touchstart",
    function (ev) {
      x0 = ev.touches[0].clientX;
    },
    { passive: true },
  );
  stage.addEventListener("touchend", function (ev) {
    if (x0 === null) return;
    var dx = ev.changedTouches[0].clientX - x0;
    x0 = null;
    if (Math.abs(dx) > 60) show(current + (dx < 0 ? 1 : -1), false);
  });

  show((parseInt(location.hash.slice(1), 10) || 1) - 1, false);
})();
