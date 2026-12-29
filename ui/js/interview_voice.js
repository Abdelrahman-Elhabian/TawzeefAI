import { api, makeIdempotencyKey } from "./api.js";
import { ensureCsrfToken } from "./auth.js";
import { createModal, element, showMessage, toast } from "./dom.js";
import { formatDate, t } from "./i18n.js";

const SAMPLE_RATE = 16000;
const CHANNELS = 1;
const BYTES_PER_CHUNK = 3200;
const STATUS_LABELS = {
  scheduled: "applicationStatusInterviewScheduled",
  ready: "interviewStatus",
  in_progress: "applicationStatusInterviewInProgress",
  paused: "interviewStatus",
  disconnected: "interviewStatus",
  completed: "interviewComplete",
  withdrawn: "applicationStatusWithdrawn",
  needs_reschedule: "rebook",
};

let connection = null;
let audioContext = null;
let inputStream = null;
let sourceNode = null;
let workletNode = null;
let silentGain = null;
let recording = false;
let turnSequence = 1;
let promptAudio = null;
let chunkSequence = 0;
let latestDraft = "";
let draftIdempotencyKey = "";
let audioMode = "text";
let activeView = null;
let blurHandler = null;

function conflictErrorText(error) {
  const detail = error?.detail;
  if (typeof detail === "string") {
    if (detail.startsWith("application transition ") && detail.endsWith(" -> interview is not allowed")) {
      return t("applicationInterviewPrerequisite");
    }
    return detail;
  }
  if (detail && typeof detail === "object") {
    if (typeof detail.message === "string") return detail.message;
    if (typeof detail.code === "string") return detail.code;
  }
  return t("errorConflict");
}

function requestError(error) {
  if (error.code === "csrf_token_unavailable") return t("errorUnauthorized");
  if (error.status === 401) return t("errorUnauthorized");
  if (error.status === 403) return t("errorForbidden");
  if (error.status === 404) return t("errorNotFound");
  if (error.status === 409) return conflictErrorText(error);
  if (error.status === 413) return t("errorUploadTooLarge");
  if (error.status === 422) return t("errorInvalidRequest");
  if (error.status === 429) {
    const seconds = Number(error.retryAfter || error.detail?.retry_after || 0);
    return t("rateLimited", { seconds: Math.max(1, seconds) });
  }

  if (error instanceof TypeError || error.name === "TypeError") return t("errorNetwork");
  return t("errorGeneric");
}

async function ensureInterviewCsrf(feedback) {
  const ready = await ensureCsrfToken();
  if (!ready) showMessage(feedback, t("errorUnauthorized"), "warning");
  return ready;
}

function questionText(prompt, language) {
  if (!prompt) return "";
  if (language === "ar" && prompt.text_ar) return prompt.text_ar;
  if (language === "en" && prompt.text_en) return prompt.text_en;
  if (language === "mixed") return prompt.text_ar || prompt.text_en || "";
  return prompt.text_en || prompt.text_ar || "";
}

function button(labelKey, className = "button", type = "button") {
  return element("button", { className, type, textContent: t(labelKey) });
}

function safeSourceLabel(source) {
  if (typeof source === "string") return source;
  if (!source || typeof source !== "object") return "";
  return [source.title, source.section, source.doc_name]
    .filter((value) => typeof value === "string" && value.trim())
    .join(" · ");
}

function setTurnStatus(labelKey, state = "ready") {
  const statuses = activeView?.root.querySelectorAll("#turn-status, #turn-status-sidebar");
  if (!statuses) return;
  statuses.forEach((status) => {
    status.dataset.state = state;
    status.textContent = t(labelKey);
  });
}

function updateVoiceControls(view = activeView) {
  const root = view?.root;
  if (!root) return;
  const voiceAllowed = view.state?.mode !== "text";
  const voiceConnected = voiceAllowed && view.socketReady;
  root.querySelector("#push-to-talk")?.toggleAttribute("hidden", !voiceConnected);
  root.querySelector("#interrupt-button")?.toggleAttribute("hidden", !voiceConnected);
  root.querySelector("#reconnect-button")?.toggleAttribute("hidden", !voiceAllowed || voiceConnected);
  root.querySelector("#draft-panel button:nth-of-type(2)")?.toggleAttribute("hidden", !voiceConnected);
}

function setMeter(level = 0) {
  const meter = activeView?.root.querySelector("#audio-meter");
  if (!meter) return;
  const normalized = Math.max(0, Math.min(1, Number(level) || 0));
  meter.dataset.active = String(recording);
  const bars = meter.querySelectorAll("span");
  bars.forEach((bar, index) => {
    const variation = 0.45 + ((index * 7) % 11) / 18;
    const bucket = Math.max(0, Math.min(5, Math.round(normalized * variation * 12)));
    bar.dataset.level = String(bucket);
  });
}

function updateQuestion(state) {
  const prompt = state.current_question;
  const language = state.preferred_lang || "mixed";
  const question = activeView?.root.querySelector("#current-question");
  if (question) {
    question.textContent = questionText(prompt, language);
    question.setAttribute("dir", "auto");
  }
  const progress = activeView?.root.querySelector("#interview-progress");
  if (progress) {
    const current = Math.min((state.current_step_index || 0) + 1, state.total_steps || 1);
    progress.textContent = t("interviewProgress", {
      current: state.completed ? state.total_steps : current,
      total: state.total_steps || 1,
    });
  }
  turnSequence = Math.max(1, Number(state.active_turn_seq) + 1 || 1);
}

function setDraft(text) {
  latestDraft = String(text || "");
  draftIdempotencyKey = makeIdempotencyKey();
  const panel = activeView?.root.querySelector("#draft-panel");
  const textarea = activeView?.root.querySelector("#transcript-draft");
  if (textarea) {
    textarea.value = latestDraft;
    textarea.setAttribute("dir", "auto");
  }
  if (panel) panel.hidden = false;
  setTurnStatus("turnConfirm", "ready");
}

function renderQaReply(reply, paused = true) {
  const thread = activeView?.root.querySelector("#qa-thread");
  if (!thread) return;
  const status = typeof reply?.answer_status === "string" ? reply.answer_status.toLowerCase() : "";
  const answer = typeof reply?.answer_text === "string"
    ? reply.answer_text
    : typeof reply?.answer === "string" ? reply.answer : "";
  const question = typeof reply?.question_text === "string"
    ? reply.question_text
    : typeof reply?.question === "string" ? reply.question : "";
  const abstained = status.includes("abstain") || status.includes("no_answer") || !answer;
  const opened = status.includes("inquiry") || status.includes("hr");
  const content = element("article", { className: "qa-message", dir: "auto" }, [
    question ? element("p", { className: "muted", dir: "auto", textContent: question }) : null,
    element("strong", { textContent: opened ? t("inquiryOpened") : abstained ? t("answerAbstained") : t("answerCited") }),
    answer && !abstained ? element("p", { dir: "auto", textContent: answer }) : null,
  ]);
  const sources = Array.isArray(reply?.sources) ? reply.sources : [];
  if (sources.length && !abstained) {
    content.append(element("ul", {}, sources.map((source) => {
      const label = safeSourceLabel(source);
      return label ? element("li", { dir: "auto", textContent: label }) : null;
    })));
  }
  thread.prepend(content);
  const banner = activeView.root.querySelector("#pause-banner");
  if (banner && paused) {
    const summary = opened ? t("inquiryOpened") : abstained ? t("answerAbstained") : t("answerCited");
    banner.replaceChildren(
      element("strong", { textContent: t("pausedForQuestion") }),
      element("p", { textContent: summary }),
      answer && !abstained ? element("p", { dir: "auto", textContent: answer }) : null,
    );
    banner.hidden = false;
  }
  if (paused) {
    const resumeButton = activeView.root.querySelector("#resume-interview");
    if (resumeButton) resumeButton.hidden = false;
    setTurnStatus("pausedForQuestion", "ready");
  }
}

function handleSocketMessage(raw, view) {
  if (view !== activeView || view.destroyed) return;
  let message;
  try {
    message = JSON.parse(raw);
  } catch (error) {
    if (error instanceof SyntaxError) {
      showMessage(activeView.root.querySelector("#voice-feedback"), t("errorGeneric"), "error");
      return;
    }
    throw error;
  }
  if (message.type === "auth_ok") {
    view.socketReady = true;
    view.seatGeneration = message.seat_generation;
    updateVoiceControls(view);
    view.heartbeatTimer = window.setInterval(() => {
      if (view.socketReady && view.socket?.readyState === WebSocket.OPEN) {
        view.socket.send(JSON.stringify({
          type: "heartbeat",
          seat_generation: view.seatGeneration,
        }));
      }
    }, 15000);
    setTurnStatus("turnReady", "ready");
  } else if (message.type === "transcript_draft") {
    setDraft(message.text);
    setTurnStatus("turnConfirm", "ready");
  } else if (message.type === "vad_status") {
    setTurnStatus("turnListening", "listening");
  } else if (message.type === "audio_cancelled") {
    setTurnStatus("turnReady", "ready");
  } else if (message.type === "candidate_qa_reply") {
    renderQaReply(message);
  } else if (message.type === "error") {
    showMessage(activeView.root.querySelector("#voice-feedback"), message.code || t("errorGeneric"), "error");
    if (!view.socketReady) view.authFailed = true;
  }
}

async function connectSocket(interviewId, lang) {
  activeView.authFailed = false;
  activeView.socketReady = false;
  const ticketData = await api(`/v1/interviews/${encodeURIComponent(interviewId)}/ws-ticket`, { method: "POST" });
  const socketUrl = new URL(ticketData.ws_path, window.location.href);
  if (socketUrl.origin !== window.location.origin || socketUrl.search || socketUrl.hash) {
    throw new Error("unsafe_websocket_path");
  }
  socketUrl.protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
  window.clearInterval(activeView.heartbeatTimer);
  connection?.close(1000, "replaced");
  const socket = new WebSocket(socketUrl);
  connection = socket;
  activeView.socket = socket;
  const view = activeView;
  await new Promise((resolve, reject) => {
    const timeout = window.setTimeout(() => {
      socket.close(1000, "authentication_timeout");
      reject(new Error("websocket_auth_timeout"));
    }, 10000);
    socket.addEventListener("open", () => {
      socket.send(JSON.stringify({ type: "auth", ticket: ticketData.ticket, lang }));
    }, { once: true });
    socket.addEventListener("message", (event) => {
      if (socket !== view.socket) return;
      handleSocketMessage(event.data, view);
      if (view.authFailed) {
        window.clearTimeout(timeout);
        reject(new Error("websocket_auth_failed"));
      } else if (view.socketReady) {
        window.clearTimeout(timeout);
        resolve();
      }
    });
    socket.addEventListener("error", () => {
      window.clearTimeout(timeout);
      reject(new Error("websocket_connection_failed"));
    }, { once: true });
    socket.addEventListener("close", () => {
      window.clearTimeout(timeout);
      if (socket !== view.socket) return;
      window.clearInterval(view.heartbeatTimer);
      const authenticated = view.socketReady;
      view.socketReady = false;
      updateVoiceControls(view);
      if (!view.authFailed && !authenticated) reject(new Error("websocket_closed_before_authentication"));
      if (activeView === view && !view.destroyed) {
        showMessage(view.root.querySelector("#voice-feedback"), t("disconnected"), "warning");
        setTurnStatus("disconnected", "disconnected");
        void closeMicrophone();
      }
    });
  });
}

function encodePcm16(samples) {
  if (!(samples instanceof Float32Array) || samples.length !== SAMPLE_RATE / 10) {
    throw new TypeError("pcm_chunk_must_be_100ms_mono_16khz");
  }
  const bytes = new Uint8Array(BYTES_PER_CHUNK);
  const view = new DataView(bytes.buffer);
  let sum = 0;
  for (let index = 0; index < samples.length; index += 1) {
    const sample = Math.max(-1, Math.min(1, samples[index]));
    const pcm = sample < 0 ? Math.round(sample * 32768) : Math.round(sample * 32767);
    view.setInt16(index * 2, pcm, true);
    sum += sample * sample;
  }
  return {
    bytes,
    rms: Math.min(1, Math.sqrt(sum / samples.length)),
  };
}

async function openMicrophone() {
  if (inputStream) return;
  if (!navigator.mediaDevices?.getUserMedia || typeof AudioWorkletNode === "undefined") {
    throw new Error("audio_worklet_unavailable");
  }
  inputStream = await navigator.mediaDevices.getUserMedia({
    audio: { channelCount: CHANNELS, echoCancellation: true, noiseSuppression: true },
    video: false,
  });
  try {
    audioContext = new AudioContext();
    await audioContext.audioWorklet.addModule("/assets/pcm16_worklet.js");
    sourceNode = audioContext.createMediaStreamSource(inputStream);
    workletNode = new AudioWorkletNode(audioContext, "pcm16-capture", {
      numberOfInputs: 1,
      numberOfOutputs: 1,
      outputChannelCount: [1],
      processorOptions: { targetSampleRate: SAMPLE_RATE },
    });
    silentGain = audioContext.createGain();
    silentGain.gain.value = 0;
    sourceNode.connect(workletNode);
    workletNode.connect(silentGain);
    silentGain.connect(audioContext.destination);
    workletNode.port.addEventListener("message", (event) => {
      if (!recording || !activeView?.socketReady || connection?.readyState !== WebSocket.OPEN) {
        event.data?.samples?.fill(0);
        return;
      }
      const { bytes, rms } = encodePcm16(event.data.samples);
      if (bytes.byteLength !== BYTES_PER_CHUNK) throw new Error("invalid_pcm_chunk_size");
      const encoded = btoa(String.fromCharCode(...bytes));
      bytes.fill(0);
      event.data.samples.fill(0);
      connection.send(JSON.stringify({
        type: "audio_chunk",
        turn_seq: turnSequence,
        chunk_seq: chunkSequence,
        sample_rate: SAMPLE_RATE,
        channels: CHANNELS,
        pcm16_b64: encoded,
        rms,
      }));
      chunkSequence += 1;
      setMeter(rms);
    });
    workletNode.port.start();
  } catch (error) {
    await closeMicrophone();
    throw error;
  }
}

async function closeMicrophone() {
  recording = false;
  const stream = inputStream;
  const node = workletNode;
  const source = sourceNode;
  const gain = silentGain;
  const context = audioContext;
  inputStream = null;
  workletNode = null;
  sourceNode = null;
  silentGain = null;
  audioContext = null;
  if (node) {
    const port = node.port;
    await new Promise((resolve) => {
      let timeout;
      const onMessage = (event) => {
        if (event.data?.type !== "cleared") return;
        window.clearTimeout(timeout);
        port.removeEventListener("message", onMessage);
        resolve();
      };
      port.addEventListener("message", onMessage);
      timeout = window.setTimeout(() => {
        port.removeEventListener("message", onMessage);
        resolve();
      }, 250);
      port.postMessage({ type: "clear" });
    });
    port.onmessage = null;
    port.close();
    node.disconnect();
  }
  source?.disconnect();
  gain?.disconnect();
  stream?.getTracks().forEach((track) => track.stop());
  if (context && context.state !== "closed") await context.close();
  setMeter(0);
}

function beginRecording() {
  promptAudio?.pause();
  if (!activeView?.socketReady || connection?.readyState !== WebSocket.OPEN) {
    if (activeView?.root) showMessage(activeView.root.querySelector("#voice-feedback"), t("disconnected"), "warning");
    void closeMicrophone();
    return false;
  }
  recording = true;
  audioMode = "voice";
  chunkSequence = 0;
  setMeter(0);
  setTurnStatus("turnListening", "listening");
  const talkButton = activeView.root.querySelector("#push-to-talk");
  if (talkButton) talkButton.setAttribute("aria-pressed", "true");
  return true;
}

async function finishRecording() {
  if (!recording) return;
  recording = false;
  const talkButton = activeView?.root.querySelector("#push-to-talk");
  if (talkButton) talkButton.setAttribute("aria-pressed", "false");
  if (connection?.readyState === WebSocket.OPEN) {
    connection.send(JSON.stringify({
      type: "end_speech",
      turn_seq: turnSequence,
      lang: activeView.state.preferred_lang || "mixed",
      cloud_whisper_consent: false,
    }));
  }
  setTurnStatus("turnProcessing", "ready");
  await closeMicrophone();
  const interruptButton = activeView?.root.querySelector("#interrupt-button");
  if (interruptButton) interruptButton.textContent = t("interrupt");
}

async function microphoneTest() {
  let stream;
  let context;
  try {
    if (!navigator.mediaDevices?.getUserMedia) throw new Error("microphone_unavailable");
    stream = await navigator.mediaDevices.getUserMedia({
      audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true },
      video: false,
    });
    context = new AudioContext();
    const source = context.createMediaStreamSource(stream);
    const analyser = context.createAnalyser();
    analyser.fftSize = 1024;
    source.connect(analyser);
    const samples = new Float32Array(analyser.fftSize);
    let rms = 0;
    for (let attempt = 0; attempt < 8; attempt += 1) {
      await new Promise((resolve) => window.setTimeout(resolve, 100));
      analyser.getFloatTimeDomainData(samples);
      let total = 0;
      for (const sample of samples) total += sample * sample;
      rms = Math.sqrt(total / samples.length);
    }
    source.disconnect();
    await context.close();
    context = null;
    stream.getTracks().forEach((track) => track.stop());
    stream = null;
    await api(`/v1/interviews/${encodeURIComponent(activeView.interviewId)}/mic-test`, {
      method: "POST",
      body: { sample_rate: SAMPLE_RATE, channels: CHANNELS, measured_rms: Math.min(1, rms) },
    });
    activeView.microphoneReady = rms >= 0.005 && rms < 0.92;
    if (activeView.microphoneReady) {
      showMessage(activeView.root.querySelector("#checklist-feedback"), t("microphoneReady"), "success");
    } else {
      showMessage(activeView.root.querySelector("#checklist-feedback"), t("microphoneFailed"), "warning");
    }
  } finally {
    stream?.getTracks().forEach((track) => track.stop());
    if (context && context.state !== "closed") await context.close();
  }
}

function buildChecklist(root, state) {
  const feedback = element("div", { id: "checklist-feedback", "aria-live": "polite" });
  const consent = element("input", { id: "voice-consent", type: "checkbox" });
  const textConsent = element("input", { id: "text-consent", type: "checkbox" });
  const typingTest = element("textarea", {
    id: "typing-test",
    maxlength: "250",
    placeholder: t("typingTestPlaceholder"),
    rows: "2",
    dir: "auto",
  });
  const start = button("startInterview");
  start.disabled = true;
  const checkMic = button("microphoneCheck", "button button-secondary");
  const checkTyping = button("typingTestButton", "button button-secondary");
  const textMode = button("chooseText", "button button-secondary");
  const voiceLabel = element("div", { className: "checkbox-row" }, [
    consent,
    element("label", { for: "voice-consent", textContent: t("consentVoice") }),
  ]);
  const voiceModeAvailable = state.mode !== "text";
  voiceLabel.hidden = !voiceModeAvailable;
  checkMic.hidden = !voiceModeAvailable;
  const textLabel = element("div", { className: "checkbox-row" }, [
    textConsent,
    element("label", { for: "text-consent", textContent: t("consentText") }),
  ]);
  let typingReady = false;
  const panel = element("section", { className: "card stack" }, [
    element("div", { className: "section-heading" }, [
      element("div", {}, [
        element("p", { className: "eyebrow", textContent: t("interviewTitle") }),
        element("h1", { textContent: t("checklistTitle") }),
      ]),
      element("span", { className: "status-pill", textContent: t(STATUS_LABELS[state.status] || "interviewStatus") }),
    ]),
    element("div", { className: "notice notice-info stack" }, [
      element("p", { textContent: t("aiVoiceDisclosure") }),
      element("p", { textContent: t("audioDisclosure") }),
      element("p", { textContent: t("textNoPenalty") }),
    ]),
    voiceLabel,
    element("div", { className: "field" }, [
      element("label", { for: typingTest.id, textContent: t("typingTestLabel") }),
      typingTest,
    ]),
    textLabel,
    feedback,
    element("div", { className: "card-actions" }, [checkMic, checkTyping, textMode, start]),
  ]);

  consent.addEventListener("change", () => { checkMic.disabled = !consent.checked; });
  checkTyping.addEventListener("click", () => {
    typingReady = typingTest.value.trim().length >= 5;
    showMessage(
      feedback,
      t(typingReady ? "typingTestPassed" : "typingTestRequired"),
      typingReady ? "success" : "warning",
    );
  });
  typingTest.addEventListener("input", () => { typingReady = false; });
  checkMic.disabled = true;
  checkMic.addEventListener("click", async () => {
    checkMic.disabled = true;
    try {
      if (!consent.checked) {
        showMessage(feedback, t("consentPlease"), "warning");
        return;
      }
      if (!await ensureInterviewCsrf(feedback)) return;
      await api(`/v1/interviews/${encodeURIComponent(activeView.interviewId)}/consent`, {
        method: "POST",
        body: { consent_type: "interview_voice", notice_version: "v1.0", granted: true },
      });
      await microphoneTest();
      audioMode = "voice";
      start.disabled = !activeView.microphoneReady;
    } catch (error) {
      activeView.microphoneReady = false;
      showMessage(
        feedback,
        error?.status ? requestError(error) : t("microphoneFailed"),
        error?.status ? "error" : "warning",
      );
      start.disabled = true;
    } finally {
      checkMic.disabled = !consent.checked;
    }
  });
  textMode.addEventListener("click", async () => {
    if (!textConsent.checked) {
      showMessage(feedback, t("consentPlease"), "warning");
      textConsent.focus();
      return;
    }
    if (!typingReady) {
      showMessage(feedback, t("typingTestRequired"), "warning");
      typingTest.focus();
      return;
    }
    textMode.disabled = true;
    try {
      if (!await ensureInterviewCsrf(feedback)) return;
      await api(`/v1/interviews/${encodeURIComponent(activeView.interviewId)}/consent`, {
        method: "POST",
        body: { consent_type: "interview_text", notice_version: "v1.0", granted: true },
      });
      audioMode = "text";
      activeView.microphoneReady = true;
      showMessage(feedback, t("textNoPenalty"), "success");
      start.disabled = false;
    } catch (error) {
      showMessage(feedback, requestError(error), "error");
    } finally {
      textMode.disabled = false;
    }
  });
  start.addEventListener("click", async () => {
    start.disabled = true;
    try {
      if (!await ensureInterviewCsrf(feedback)) return;
      await api(`/v1/interviews/${encodeURIComponent(activeView.interviewId)}/start`, { method: "POST" });
      const current = await api(`/v1/interviews/${encodeURIComponent(activeView.interviewId)}`);
      activeView.state = current;
      if (audioMode === "voice") await connectSocket(activeView.interviewId, current.preferred_lang || "mixed");
      renderStudio(root, current, activeView.interviewId);
    } catch (error) {
      showMessage(feedback, requestError(error), "error");
      start.disabled = false;
    }
  });
  root.replaceChildren(panel);
}

function renderStudio(root, state, interviewId) {
  activeView.state = state;
  activeView.root = root;
  activeView.interviewId = interviewId;
  activeView.destroyed = false;
  const question = element("p", {
    className: "question-text",
    id: "current-question",
    dir: "auto",
    textContent: questionText(state.current_question, state.preferred_lang || "mixed"),
  });
  const progress = element("p", {
    className: "muted",
    id: "interview-progress",
    textContent: t("interviewProgress", {
      current: Math.min((state.current_step_index || 0) + 1, state.total_steps || 1),
      total: state.total_steps || 1,
    }),
  });
  const status = element("span", { className: "turn-status", id: "turn-status", textContent: t("turnReady") });
  status.dataset.state = "ready";
  const pauseBanner = element("div", { className: "notice notice-info stack", id: "pause-banner", hidden: true });
  const sidebarStatus = element("span", { className: "turn-status", id: "turn-status-sidebar", textContent: t("turnReady") });
  sidebarStatus.dataset.state = "ready";
  const meter = element("div", { className: "audio-meter", id: "audio-meter", role: "img", "aria-label": t("turnReady") });
  for (let index = 0; index < 18; index += 1) meter.append(element("span", { "aria-hidden": "true", dataset: { level: "0" } }));
  const captions = element("textarea", {
    className: "field transcript-editor",
    id: "transcript-draft",
    "aria-label": t("transcriptDraft"),
    placeholder: t("transcriptPlaceholder"),
    dir: "auto",
    rows: "5",
  });
  const draftPanel = element("section", { className: "panel stack", id: "draft-panel", hidden: true }, [
    element("h2", { textContent: t("transcriptDraft") }),
    captions,
    element("div", { className: "card-actions" }, [
      button("confirmAnswer", "button"),
      button("reRecord", "button button-secondary"),
      button("switchToTyping", "button button-quiet"),
    ]),
  ]);
  const controls = element("div", { className: "card-actions" }, [
    element("button", { id: "replay-question", className: "button button-secondary", type: "button", textContent: t("replayQuestion") }),
    element("button", { id: "push-to-talk", className: "button", type: "button", "aria-pressed": "false", textContent: t("pushToTalk") }),
    element("button", { id: "interrupt-button", className: "button button-danger", type: "button", textContent: t("interrupt") }),
  ]);
  const typeForm = element("form", { className: "form", id: "typed-answer-form" }, [
    element("label", { hidden: Boolean(state.text_consent), id: "switch-text-consent" }, [
      element("input", { type: "checkbox", required: !state.text_consent }),
      element("span", { textContent: t("consentText") }),
    ]),
    element("label", { for: "typed-answer", className: "field-label", textContent: t("typeAnswer") }),
    element("textarea", {
      id: "typed-answer",
      name: "typed-answer",
      placeholder: t("typePlaceholder"),
      maxlength: "8000",
      required: true,
      dir: "auto",
      rows: "5",
    }),
    button("continue", "button button-secondary", "submit"),
  ]);
  const feedback = element("div", { id: "voice-feedback", "aria-live": "polite" });
  const fontControls = element("div", { className: "card-actions", id: "font-controls", role: "group", "aria-label": t("fontSize") }, [
    element("button", { className: "button button-quiet button-small", type: "button", "aria-label": t("fontDecrease"), textContent: t("fontSmaller") }),
    element("button", { className: "button button-quiet button-small", type: "button", "aria-label": t("fontReset"), textContent: t("fontDefault") }),
    element("button", { className: "button button-quiet button-small", type: "button", "aria-label": t("fontIncrease"), textContent: t("fontLarger") }),
  ]);
  const qaInput = element("input", {
    id: "side-question",
    name: "question",
    type: "text",
    dir: "auto",
    maxlength: "1000",
    minlength: "2",
    placeholder: t("sideQuestionPlaceholder"),
    required: true,
  });
  const qaForm = element("form", { className: "form", id: "qa-form" }, [
    element("label", { for: qaInput.id, className: "field-label", textContent: t("questionSideTitle") }),
    qaInput,
    button("askQuestion", "button button-secondary", "submit"),
  ]);
  const qaThread = element("div", { className: "qa-thread", id: "qa-thread" });
  const qaPanel = element("aside", { className: "panel stack" }, [
    element("h2", { textContent: t("questionSideTitle") }),
    element("p", { className: "muted", textContent: t("questionSideIntro") }),
    qaForm,
    qaThread,
    element("button", { id: "resume-interview", className: "button button-secondary", type: "button", textContent: t("resumeInterview") }),
  ]);
  const actionPanel = element("aside", { className: "panel stack" }, [
    element("h2", { textContent: t("interviewStatus") }),
    sidebarStatus,
    progress,
    element("p", { className: "notice notice-info", id: "tts-disclosure", textContent: t("aiVoiceDisclosure") }),
    fontControls,
    element("button", { id: "reconnect-button", className: "button button-secondary", type: "button", textContent: t("reconnect") }),
    element("button", { id: "rebook-button", className: "button button-quiet", type: "button", textContent: t("rebook") }),
    element("button", { id: "withdraw-button", className: "button button-danger", type: "button", textContent: t("withdraw") }),
  ]);
  const layout = element("section", { className: "stack" }, [
    element("div", { className: "section-heading" }, [
      element("div", {}, [
        element("p", { className: "eyebrow", textContent: t("interviewTitle") }),
        element("h1", { textContent: state.job_id || t("interviewTitle") }),
      ]),
    ]),
    feedback,
    element("div", { className: "studio-layout" }, [
      element("div", { className: "stack" }, [
        element("article", { className: "card question-card" }, [
          element("p", { className: "eyebrow", textContent: t("question") }),
          question,
          pauseBanner,
          meter,
          status,
          controls,
          typeForm,
        ]),
        draftPanel,
      ]),
      element("div", { className: "stack" }, [actionPanel, qaPanel]),
    ]),
  ]);
  root.replaceChildren(layout);
  activeView.root = root;
  activeView.draftPanel = draftPanel;
  activeView.socketReady = Boolean(connection?.readyState === WebSocket.OPEN);
  activeView.interruptButton = root.querySelector("#interrupt-button");
  root.querySelector("#resume-interview").hidden = state.status !== "paused";
  updateVoiceControls(activeView);
  if (blurHandler) window.removeEventListener("blur", blurHandler);
  if (Array.isArray(state.inquiries)) {
    state.inquiries.forEach((inquiry) => renderQaReply(inquiry, state.status === "paused"));
  }
  updateQuestion(state);
  installStudioHandlers(state, interviewId);
}

function installStudioHandlers(state, interviewId) {
  const root = activeView.root;
  const talk = root.querySelector("#push-to-talk");
  const errors = root.querySelector("#voice-feedback");
  let pressRequested = false;

  const pressStart = async (event) => {
    event.preventDefault();
    if (pressRequested || recording) return;
    pressRequested = true;
    try {
      if (!activeView.socketReady || connection?.readyState !== WebSocket.OPEN) {
        showMessage(errors, t("disconnected"), "warning");
        pressRequested = false;
        return;
      }
      await openMicrophone();
      if (!pressRequested) {
        await closeMicrophone();
        return;
      }
      beginRecording();
    } catch {
      pressRequested = false;
      showMessage(errors, t("textFallback"), "warning");
      const editor = root.querySelector("#typed-answer");
      editor?.focus();
    }
  };
  const pressEnd = (event) => {
    if (event) event.preventDefault();
    pressRequested = false;
    if (recording) void finishRecording();
  };
  talk.addEventListener("pointerdown", async (event) => {
    talk.setPointerCapture?.(event.pointerId);
    await pressStart(event);
  });
  talk.addEventListener("pointerup", pressEnd);
  talk.addEventListener("pointercancel", pressEnd);
  talk.addEventListener("lostpointercapture", pressEnd);
  talk.addEventListener("keydown", (event) => {
    if ((event.key === " " || event.key === "Enter") && !event.repeat) void pressStart(event);
  });
  talk.addEventListener("keyup", (event) => {
    if (event.key === " " || event.key === "Enter") pressEnd(event);
  });
  blurHandler = pressEnd;
  window.addEventListener("blur", blurHandler);

  const replay = root.querySelector("#replay-question");
  replay?.addEventListener("click", () => {
    const prompt = activeView.state.current_question;
    if (!prompt?.tts?.available) {
      showMessage(errors, t("textFallback"), "warning");
      return;
    }
    promptAudio?.pause();
    promptAudio = new Audio(`/v1/interviews/${encodeURIComponent(activeView.interviewId)}/prompt.wav`);
    promptAudio.play().catch(() => showMessage(errors, t("textFallback"), "warning"));
  });

  const interruptButton = root.querySelector("#interrupt-button");
  interruptButton?.addEventListener("click", async () => {
    promptAudio?.pause();
    if (recording) {
      await finishRecording();
      return;
    }
    if (!activeView.socketReady || connection?.readyState !== WebSocket.OPEN) {
      showMessage(errors, t("disconnected"), "warning");
      return;
    }
    connection.send(JSON.stringify({ type: "barge_in", turn_seq: turnSequence }));
    try {
      await openMicrophone();
      if (beginRecording()) interruptButton.textContent = t("releaseToSend");
    } catch {
      showMessage(errors, t("textFallback"), "warning");
    }
  });

  const typeForm = root.querySelector("#typed-answer-form");
  typeForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const text = root.querySelector("#typed-answer").value.trim();
    if (!text) {
      showMessage(errors, t("answerRequired"), "warning");
      return;
    }
    const consent = typeForm.querySelector("#switch-text-consent input");
    if (consent.required) {
      if (!consent.checked || !await ensureInterviewCsrf(errors)) return;
      try {
        await api(`/v1/interviews/${encodeURIComponent(interviewId)}/consent`, {
          method: "POST",
          body: { consent_type: "interview_text", notice_version: "v1.0", granted: true },
        });
      } catch (error) {
        showMessage(errors, requestError(error), "error");
        return;
      }
      consent.required = false;
      consent.parentElement.hidden = true;
    }
    setDraft(text);
    audioMode = "text";
  });
  root.querySelector("#draft-panel button").addEventListener("click", () => void confirmDraft(interviewId));
  root.querySelector("#draft-panel button:nth-of-type(2)").addEventListener("click", () => {
    setDraft("");
    root.querySelector("#draft-panel").hidden = true;
    audioMode = "voice";
    root.querySelector("#push-to-talk")?.focus();
  });
  root.querySelector("#draft-panel button:nth-of-type(3)").addEventListener("click", () => {
    const transcript = root.querySelector("#transcript-draft").value;
    root.querySelector("#typed-answer").value = transcript;
    root.querySelector("#draft-panel").hidden = true;
    audioMode = "text";
    root.querySelector("#typed-answer")?.focus();
  });
  root.querySelector("#transcript-draft").addEventListener("input", (event) => {
    if (event.currentTarget.value !== latestDraft) {
      latestDraft = event.currentTarget.value;
      draftIdempotencyKey = makeIdempotencyKey();
    }
  });

  const questionForm = root.querySelector("#qa-form");
  questionForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const question = qaInputValue(root);
    if (question.length < 2) return;
    const submit = questionForm.querySelector("button");
    submit.disabled = true;
    try {
      if (!await ensureInterviewCsrf(errors)) return;
      if (activeView.state.status !== "paused") {
        await api(`/v1/interviews/${encodeURIComponent(interviewId)}/pause`, {
          method: "POST",
          body: { reason: "candidate_role_question" },
        });
        activeView.state.status = "paused";
      }
      const reply = await api(`/v1/interviews/${encodeURIComponent(interviewId)}/side-question`, {
        method: "POST",
        body: { question },
      });
      renderQaReply({ ...reply, question_text: question });
      root.querySelector("#side-question").value = "";
    } catch (error) {
      showMessage(errors, requestError(error), "error");
    } finally {
      submit.disabled = false;
    }
  });
  const resumeButton = root.querySelector("#resume-interview");
  resumeButton.addEventListener("click", async () => {
    resumeButton.disabled = true;
    try {
      if (!await ensureInterviewCsrf(errors)) return;
      await api(`/v1/interviews/${encodeURIComponent(interviewId)}/resume`, { method: "POST" });
      const fresh = await api(`/v1/interviews/${encodeURIComponent(interviewId)}`);
      activeView.state = fresh;
      updateQuestion(fresh);
      activeView.state.status = fresh.status;
      root.querySelector("#pause-banner").hidden = true;
      resumeButton.hidden = true;
      if (fresh.mode !== "text" && fresh.voice_consent) {
        await connectSocket(interviewId, fresh.preferred_lang || "mixed");
      }
      setTurnStatus("turnReady", "ready");
    } catch (error) {
      showMessage(errors, requestError(error), "error");
    } finally {
      resumeButton.disabled = false;
    }
  });

  const reconnect = root.querySelector("#reconnect-button");
  reconnect?.addEventListener("click", () => void reconnectVoice(interviewId, errors));
  const rebook = root.querySelector("#rebook-button");
  rebook?.addEventListener("click", () => void openRebookPicker(interviewId));
  const withdraw = root.querySelector("#withdraw-button");
  withdraw?.addEventListener("click", async () => {
    if (!window.confirm(t("withdraw"))) return;
    try {
      if (!await ensureInterviewCsrf(errors)) return;
      await api(`/v1/interviews/${encodeURIComponent(interviewId)}/withdraw`, {
        method: "POST",
        body: { reason: "candidate_requested_withdrawal" },
      });
      const fresh = await api(`/v1/interviews/${encodeURIComponent(interviewId)}`);
      activeView.state = fresh;
      renderTerminal(root, fresh, interviewId);
    } catch (error) {
      showMessage(errors, requestError(error), "error");
    }
  });

  const fontGroup = root.querySelector("#font-controls");
  if (fontGroup) {
    const buttons = [...fontGroup.querySelectorAll("button")];
    buttons[0]?.addEventListener("click", () => setFontSize(root, "small"));
    buttons[1]?.addEventListener("click", () => setFontSize(root, "normal"));
    buttons[2]?.addEventListener("click", () => setFontSize(root, "large"));
  }
  void state;
}

function qaInputValue(root) {
  return root.querySelector("#side-question")?.value.trim() || "";
}

function setFontSize(root, size) {
  const question = root.querySelector(".question-card");
  if (!question) return;
  question.classList.remove("font-small", "font-normal", "font-large");
  question.classList.add(`font-${size}`);
}

async function confirmDraft(interviewId) {
  const textarea = activeView.root.querySelector("#transcript-draft");
  const feedback = activeView.root.querySelector("#voice-feedback");
  const confirmedText = textarea.value.trim();
  if (!confirmedText) {
    showMessage(feedback, t("answerRequired"), "warning");
    textarea.focus();
    return;
  }
  const submit = activeView.root.querySelector("#draft-panel button");
  submit.disabled = true;
  try {
    if (!await ensureInterviewCsrf(feedback)) return;
    const result = await api(`/v1/interviews/${encodeURIComponent(interviewId)}/turns/confirm`, {
      method: "POST",
      body: {
        turn_seq: turnSequence,
        confirmed_text: confirmedText,
        modality: audioMode,
        lang_detected: activeView.state.preferred_lang || "mixed",
      },
      idempotencyKey: draftIdempotencyKey || makeIdempotencyKey(),
    });
    latestDraft = "";
    draftIdempotencyKey = "";
    activeView.root.querySelector("#draft-panel").hidden = true;
    activeView.root.querySelector("#typed-answer").value = "";
    toast(t("answerConfirmed"), "success");
    const fresh = await api(`/v1/interviews/${encodeURIComponent(interviewId)}`);
    activeView.state = fresh;
    updateQuestion(fresh);
    setTurnStatus("turnReady", "ready");
    if (result.completed || fresh.completed) renderTerminal(activeView.root, fresh, interviewId);
  } catch (error) {
    showMessage(feedback, requestError(error), "error");
  } finally {
    submit.disabled = false;
  }
}

async function reconnectVoice(interviewId, feedback) {
  try {
    if (!await ensureInterviewCsrf(feedback)) return;
    await api(`/v1/interviews/${encodeURIComponent(interviewId)}/resume`, { method: "POST" });
    const state = await api(`/v1/interviews/${encodeURIComponent(interviewId)}`);
    activeView.state = state;
    await connectSocket(interviewId, state.preferred_lang || "mixed");
    renderStudio(activeView.root, state, interviewId);
    showMessage(feedback, t("turnReady"), "success");
  } catch (error) {
    showMessage(feedback, requestError(error), "error");
  }
}

async function openRebookPicker(interviewId) {
  const state = activeView.state;
  const feedback = element("div", { "aria-live": "polite" });
  const slotSelect = element("select", { id: "rebook-slot", required: true });
  const language = element("select", { id: "rebook-language" }, [
    element("option", { value: "mixed", textContent: t("languageMixed") }),
    element("option", { value: "ar", textContent: t("languageArabic") }),
    element("option", { value: "en", textContent: t("languageEnglish") }),
  ]);
  const mode = element("select", { id: "rebook-mode" }, [
    element("option", { value: "mixed", textContent: t("voiceAndText") }),
    element("option", { value: "text", textContent: t("textOnly") }),
  ]);
  const form = element("form", { className: "form" }, [
    element("p", { className: "muted", textContent: t("scheduleIntro") }),
    element("label", { for: slotSelect.id, textContent: t("scheduleTitle") }),
    slotSelect,
    element("label", { for: language.id, textContent: t("preferredLanguage") }),
    language,
    element("label", { for: mode.id, textContent: t("interviewMode") }),
    mode,
    feedback,
    button("rebook", "button", "submit"),
  ]);
  const modal = createModal({ title: t("rebook"), body: form, closeLabel: t("close") });

  async function loadSlots() {
    const slots = await api(`/v1/slots?job_id=${encodeURIComponent(state.job_id)}`);
    slotSelect.replaceChildren(...slots.map((slot) => element("option", {
      value: slot.id,
      textContent: `${formatDate(slot.start_at)} – ${formatDate(slot.end_at)}`,
    })));
    if (!slots.length) showMessage(feedback, t("noSlots"), "warning");
    return slots.length;
  }

  try {
    if (!await loadSlots()) return;
  } catch (error) {
    showMessage(feedback, requestError(error), "error");
    return;
  }
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const submit = form.querySelector("button");
    submit.disabled = true;
    try {
      if (!await ensureInterviewCsrf(feedback)) return;
      const result = await api(`/v1/interviews/${encodeURIComponent(interviewId)}/rebook`, {
        method: "POST",
        body: {
          slot_id: slotSelect.value,
          preferred_lang: language.value,
          mode: mode.value,
          reason: "candidate_requested_reschedule",
        },
      });
      modal.close();
      window.location.hash = `#/interview/${encodeURIComponent(result.interview_id)}`;
    } catch (error) {
      if (error?.status === 409 && error.code === "slot_unavailable") {
        showMessage(feedback, t("slotConflict"), "warning");
        try {
          await loadSlots();
        } catch (refreshError) {
          showMessage(feedback, requestError(refreshError), "error");
        }
      } else {
        showMessage(feedback, requestError(error), "error");
      }
    } finally {
      submit.disabled = false;
    }
  });
}

function renderTerminal(root, state, interviewId) {
  if (state.status === "in_progress" && !state.completed) return;
  const feedback = element("div", { "aria-live": "polite", "aria-atomic": "true" });
  const actions = element("div", { className: "card-actions" }, [
    button("rebook", "button button-secondary"),
    button("withdraw", "button button-danger"),
  ]);
  const card = element("section", { className: "card stack" }, [
    element("p", { className: "eyebrow", textContent: t("interviewTitle") }),
    element("h1", { textContent: state.completed ? t("interviewComplete") : t(STATUS_LABELS[state.status] || "interviewStatus") }),
    element("span", { className: "status-pill", textContent: t(STATUS_LABELS[state.status] || "interviewStatus") }),
    actions,
    feedback,
  ]);
  root.replaceChildren(card);
  const buttons = actions.querySelectorAll("button");
  buttons[0].addEventListener("click", () => void openRebookPicker(interviewId));
  buttons[1].addEventListener("click", async () => {
    if (!window.confirm(t("withdraw"))) return;
    try {
      if (!await ensureInterviewCsrf(feedback)) return;
      await api(`/v1/interviews/${encodeURIComponent(interviewId)}/withdraw`, {
        method: "POST",
        body: { reason: "candidate_requested_withdrawal" },
      });
      toast(t("applicationStatusWithdrawn"), "success");
    } catch (error) {
      showMessage(feedback, requestError(error), "error");
    }
  });
}

function renderRecovery(root, state, interviewId) {
  const feedback = element("div", { "aria-live": "polite" });
  const card = element("section", { className: "card stack" }, [
    element("p", { className: "eyebrow", textContent: t("interviewTitle") }),
    element("h1", { textContent: t(STATUS_LABELS[state.status] || "interviewStatus") }),
    element("p", { className: "muted", textContent: t("disconnected") }),
    feedback,
    element("div", { className: "card-actions" }, [
      button("reconnect", "button"),
      button("rebook", "button button-secondary"),
      button("withdraw", "button button-danger"),
    ]),
  ]);
  root.replaceChildren(card);
  const [reconnect, rebook, withdraw] = card.querySelectorAll("button");
  reconnect.addEventListener("click", () => void reconnectVoice(interviewId, feedback));
  rebook.addEventListener("click", () => void openRebookPicker(interviewId));
  withdraw.addEventListener("click", async () => {
    if (!window.confirm(t("withdraw"))) return;
    try {
      if (!await ensureInterviewCsrf(feedback)) return;
      await api(`/v1/interviews/${encodeURIComponent(interviewId)}/withdraw`, {
        method: "POST",
        body: { reason: "candidate_requested_withdrawal" },
      });
      toast(t("applicationStatusWithdrawn"), "success");
      renderTerminal(root, { ...state, status: "withdrawn" }, interviewId);
    } catch (error) {
      showMessage(feedback, requestError(error), "error");
    }
  });
}

export async function renderInterview(root, interviewId) {
  if (activeView) {
    activeView.destroyed = true;
    window.clearInterval(activeView.heartbeatTimer);
  }
  if (blurHandler) {
    window.removeEventListener("blur", blurHandler);
    blurHandler = null;
  }
  promptAudio?.pause();
  if (connection && connection.readyState !== WebSocket.CLOSED) connection.close(1000, "view_changed");
  connection = null;
  await closeMicrophone();
  latestDraft = "";
  draftIdempotencyKey = "";
  activeView = {
    root,
    interviewId,
    socket: null,
    socketReady: false,
    microphoneReady: false,
    destroyed: false,
    state: null,
  };
  root.replaceChildren(element("p", { className: "muted", textContent: t("loading") }));
  try {
    const state = await api(`/v1/interviews/${encodeURIComponent(interviewId)}`);
    activeView.state = state;
    audioMode = state.mode === "text" ? "text" : "voice";
    turnSequence = Math.max(1, Number(state.active_turn_seq) + 1 || 1);
    if (state.status === "completed" || state.status === "withdrawn" || state.status === "cancelled") {
      renderTerminal(root, state, interviewId);
    } else if (state.status === "in_progress" || state.status === "paused") {
      audioMode = state.mode === "text" ? "text" : "voice";
      renderStudio(root, state, interviewId);
      if (state.status === "paused") {
        showMessage(root.querySelector("#voice-feedback"), t("pausedForQuestion"), "warning");
      }
    } else if (state.status === "scheduled" || state.status === "ready") {
      buildChecklist(root, state);
    } else {
      renderRecovery(root, state, interviewId);
    }
  } catch (error) {
    showMessage(root, requestError(error), "error");
  }
}
