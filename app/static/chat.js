(function () {
  "use strict";

  var root = document.getElementById("floating-chat");
  if (!root) return;
  var panel = document.getElementById("chat-panel");
  var launcher = document.getElementById("chat-launcher");
  var close = document.getElementById("chat-close");
  var status = document.getElementById("chat-status");
  var indicator = document.getElementById("chat-indicator");
  var source = document.getElementById("chat-source");
  var scope = document.getElementById("chat-run");
  var runScope = document.getElementById("chat-run-scope");
  var messages = document.getElementById("chat-messages");
  var form = document.getElementById("chat-form");
  var question = document.getElementById("chat-question");
  var send = document.getElementById("chat-send");
  var configLoaded = false;
  var available = false;

  var welcomeMarkup = messages.innerHTML;

  function resetConversation() {
    messages.innerHTML = welcomeMarkup;
    question.value = "";
    messages.scrollTop = 0;
  }

  function applySource() {
    var guideMode = source.value === "guide";
    runScope.hidden = guideMode;
    root.querySelectorAll("[data-chat-source]").forEach(function (button) {
      button.hidden = button.dataset.chatSource !== source.value;
    });
    question.placeholder = guideMode ? "Ask how to use the portal…" : "Ask about calculated results…";
    status.textContent = guideMode ? "Ready · User guide grounded" : "Ready · Database grounded";
    resetConversation();
  }

  function setOpen(open) {
    panel.hidden = !open;
    launcher.setAttribute("aria-expanded", String(open));
    root.classList.toggle("is-open", open);
    if (open) {
      loadConfig();
      window.setTimeout(function () { question.focus(); }, 80);
    }
  }

  function element(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function renderSections(container, sections) {
    (sections || []).forEach(function (section) {
      var block = element("section", "chat-answer-section");
      if (section.title && section.title !== "Response") {
        block.appendChild(element("h4", "", section.title));
      }
      (section.paragraphs || []).forEach(function (text) {
        block.appendChild(element("p", "", text));
      });
      if ((section.bullets || []).length) {
        var list = element("ul");
        section.bullets.forEach(function (text) { list.appendChild(element("li", "", text)); });
        block.appendChild(list);
      }
      container.appendChild(block);
    });
  }

  function appendUser(text, scopeLabel) {
    var row = element("article", "chat-message user");
    row.appendChild(element("div", "chat-bubble", text));
    row.appendChild(element("small", "", scopeLabel || "Selected scope"));
    messages.appendChild(row);
    messages.scrollTop = messages.scrollHeight;
  }

  function appendAssistant(sections, meta) {
    var row = element("article", "chat-message assistant");
    var avatar = element("span", "chat-avatar", "AI");
    var content = element("div", "chat-bubble");
    renderSections(content, sections);
    row.appendChild(avatar);
    row.appendChild(content);
    if (meta) row.appendChild(element("small", "chat-meta", meta));
    messages.appendChild(row);
    messages.scrollTop = messages.scrollHeight;
  }

  function appendError(text) {
    var row = element("article", "chat-message system");
    row.appendChild(element("div", "chat-bubble", text));
    messages.appendChild(row);
    messages.scrollTop = messages.scrollHeight;
  }

  function setAvailability(data) {
    available = !!data.available;
    indicator.className = available ? "ready" : "disabled";
    if (available) {
      question.disabled = false;
      send.disabled = false;
      applySource();
    } else {
      status.textContent = !data.enabled ? "Disabled by administrator" : "API key not configured";
      question.disabled = true;
      send.disabled = true;
      question.placeholder = "Assistant is currently unavailable";
    }
  }

  async function loadConfig() {
    if (configLoaded) return;
    configLoaded = true;
    try {
      var response = await fetch("/gst8020/ai/chat/config", {
        cache: "no-store",
        headers: {"Accept": "application/json"}
      });
      if (!response.ok) throw new Error("Could not load the assistant.");
      var data = await response.json();
      setAvailability(data);
      (data.runs || []).forEach(function (run) {
        var option = element("option", "", run.label);
        option.value = String(run.id);
        scope.appendChild(option);
      });
    } catch (error) {
      available = false;
      status.textContent = "Unable to connect";
      indicator.className = "disabled";
      question.disabled = true;
      send.disabled = true;
      appendError(error.message || "The assistant could not be loaded.");
    }
  }

  form.addEventListener("submit", async function (event) {
    event.preventDefault();
    var text = question.value.trim();
    if (!available || !text) return;
    var guideMode = source.value === "guide";
    var scopeLabel = guideMode ? "User guide" : scope.options[scope.selectedIndex].textContent;
    appendUser(text, scopeLabel);
    question.value = "";
    question.disabled = true;
    send.disabled = true;
    send.textContent = "Thinking…";
    status.textContent = "Reviewing stored results…";
    var thinking = element("article", "chat-message assistant is-thinking");
    thinking.appendChild(element("span", "chat-avatar", "AI"));
    var dots = element("div", "chat-bubble");
    dots.appendChild(element("i")); dots.appendChild(element("i")); dots.appendChild(element("i"));
    thinking.appendChild(dots);
    messages.appendChild(thinking);
    messages.scrollTop = messages.scrollHeight;
    try {
      var requestedSource = source.value === "guide" ? "guide" : "results";
      var payload = new URLSearchParams(new FormData(form));
      payload.set("csrf_token_value", root.dataset.csrf || "");
      payload.set("source", requestedSource);
      payload.set("run_id", guideMode ? "0" : (scope.value || "0"));
      payload.set("question", text);
      var response = await fetch("/gst8020/ai/chat", {
        method: "POST",
        cache: "no-store",
        headers: {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
        body: payload.toString()
      });
      var contentType = response.headers.get("content-type") || "";
      var data = contentType.indexOf("application/json") >= 0 ? await response.json() : null;
      thinking.remove();
      if (!response.ok || !data || !data.ok) {
        throw new Error((data && data.message) || "The assistant could not answer that question.");
      }
      if (data.source !== requestedSource) {
        throw new Error("The answer source changed unexpectedly. Please retry the question.");
      }
      appendAssistant(data.sections, data.scope + " · " + data.evidence_count + " evidence reference" + (data.evidence_count === 1 ? "" : "s"));
    } catch (error) {
      thinking.remove();
      appendError(error.message || "The assistant could not answer that question.");
    } finally {
      question.disabled = !available;
      send.disabled = !available;
      send.textContent = "Send";
      status.textContent = available ? (source.value === "guide" ?
        "Ready · User guide grounded" : "Ready · Database grounded") : "Unavailable";
      if (available) question.focus();
    }
  });

  question.addEventListener("keydown", function (event) {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      if (typeof form.requestSubmit === "function") form.requestSubmit();
    }
  });
  scope.addEventListener("change", resetConversation);
  source.addEventListener("change", applySource);
  root.querySelectorAll("[data-chat-question]").forEach(function (button) {
    button.addEventListener("click", function () {
      if (!available) return;
      question.value = button.dataset.chatQuestion || "";
      if (typeof form.requestSubmit === "function") form.requestSubmit();
    });
  });
  launcher.addEventListener("click", function () { setOpen(panel.hidden); });
  close.addEventListener("click", function () { setOpen(false); launcher.focus(); });
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && !panel.hidden) setOpen(false);
  });
})();
