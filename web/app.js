"use strict";
const $ = id => document.getElementById(id);
let control, audio, context, worklet, stream, source, connected = false, pending = false, lastStatus;
let actionSerial = 0;
let audioMode = null, audioSerial = 0, audioReleased = false;
let listenAudio, listenContext, listenNode, listenSerial = 0;
let callerAudio, callerContext, callerNode, callerStream, callerSource, callerSerial = 0, callerBinding;
let browserCallerSelected = false;
const callerStats = {inputFrames: 0, outputFrames: 0, playedFrames: 0};
let transcriptIdentity = null, transcriptMinimumRevision = 0, clearRequest = null;
let proxyIdentity = null, pendingAction = null;
const stats = {inputFrames: 0, outputFrames: 0, playedFrames: 0, resets: 0, errors: [], playedSourceFeatures: [], postGainPeak: 0};
const listenStats = {frames: 0, played: 0, sourceFeatures: []};
window.denwamateDiagnostics = () => ({...stats, listen: {...listenStats, audioState: listenContext?.state || "closed"}, caller: {...callerStats, audioState: callerContext?.state || "closed", tracks: callerStream?.getTracks().filter(track => track.readyState === "live").length || 0}, audioState: context?.state || "closed", status: lastStatus});
const stateNames = {idle: "待機", starting: "模擬着信を準備中", "waiting-incoming": "着信待ち", greeting: "応答・先行挨拶", "mock-ai": "模擬AI応対", preparing: "交代準備中", human: "模擬人間応対", ending: "終話処理中", ended: "終話", fault: "媒体障害で終了", "handoff-failed": "交代未成立・AI停止中"};
function message(text) { $("action-message").textContent = text; }
function error(error) { stats.errors.push(String(error)); stats.errors = stats.errors.slice(-10); message(String(error)); }
const receptionHistoryKey = "denwamate.reception-history.v1";
let serverReceptionRecords = [], serverHistoryState = "確認中", serverHistoryRequest = 0, historyRefreshKey = "";
let historyReadKey = null, historyReadSerial = 0;
let historyBusy = false, historyNeedsRefresh = false, historyNotice = "";
let historyRenderKey = "";
const historyDrafts = new Map(), handlingNames = {unhandled: "未対応", in_progress: "対応中", done: "対応済み"};
function handlingOf(record) { return record.handling || {status: "unhandled", revision: 0}; }
function receptionHistory() {
  const raw = localStorage.getItem(receptionHistoryKey);
  if (raw === null) return [];
  const records = JSON.parse(raw);
  if (!Array.isArray(records) || records.some(r => !r || typeof r.id !== "string" ||
      typeof r.observedAt !== "string" || typeof r.summary !== "string")) throw new Error("invalid history");
  return records;
}
function renderReceptionHistory(records, browserUnavailable = false) {
  // Status messages can arrive repeatedly while an operator is choosing a
  // value. Do not replace the focused controls for an unchanged projection.
  const key = JSON.stringify([records, browserUnavailable, serverReceptionRecords, serverHistoryState,
    historyBusy, historyNeedsRefresh, historyNotice]);
  if (key === historyRenderKey) return;
  historyRenderKey = key;
  const ids = new Set(serverReceptionRecords.map(r => r.call_record_id));
  const stored = serverReceptionRecords.slice().reverse().map(record => {
    const li = document.createElement("li"), time = document.createElement("strong"), text = document.createElement("p");
    const source = {mock: "模擬backend", "injected-test": "Live入口・ローカル試験connector", "authorized-live-request": "実API接続要求"}[record.source] || "由来未確認";
    const end = record.end_reason === "reception-active" && record.end_status === "unconfirmed" ?
      "受付時点・終話未確認" : ({ended: "終話を観測", fault: "異常終了", unconfirmed: "終話未確認"}[record.end_status] || "終話未確認");
    const snapshot = {terminal: "Rust終端", frozen: "Rust凍結", "last-observed": "最終観測・凍結未確認", unavailable: "受付状態未取得"}[record.snapshot] || "受付状態未確認";
    const label = item => !item ? "未確認" : item.state === "missing" ? "未取得" : item.state === "refused" ? "辞退" : `${item.state === "confirmed" ? "確認済み" : "確認待ち"}: ${item.value}`;
    time.textContent = `サーバー保存: ${record.observed_at} / ${source} / ${end} (${record.end_reason}) / ${snapshot}`;
    text.textContent = `通話ID: ${record.call_record_id} / 氏名: ${label(record.fields?.name)} / 用件: ${label(record.fields?.purpose)} / 折り返し先: ${label(record.fields?.callback)}`;
    li.dataset.callId = record.call_record_id;
    const handling = handlingOf(record), labelControl = document.createElement("label"), select = document.createElement("select"), save = document.createElement("button");
    labelControl.textContent = historyNeedsRefresh ? `人の対応状況（前回読込: ${handlingNames[handling.status]}・最新未確認）` :
      `人の対応状況（保存済み: ${handlingNames[handling.status]}）`;
    select.setAttribute("aria-label", `通話 ${record.call_record_id} の人の対応状況`);
    for (const [value, name] of Object.entries(handlingNames)) {
      const option = document.createElement("option"); option.value = value; option.textContent = name; select.append(option);
    }
    select.value = historyDrafts.get(record.call_record_id) || handling.status;
    select.disabled = historyBusy || historyNeedsRefresh;
    save.type = "button"; save.textContent = "対応状況を保存";
    save.disabled = historyBusy || historyNeedsRefresh || select.value === handling.status;
    select.addEventListener("change", () => {
      historyDrafts.set(record.call_record_id, select.value);
      save.disabled = historyBusy || historyNeedsRefresh || select.value === handling.status;
    });
    save.addEventListener("click", () => setReceptionHandling(record, select.value));
    const show = document.createElement("button"), transcript = document.createElement("div");
    show.type = "button"; show.textContent = "この通話の全文を表示";
    show.addEventListener("click", async () => {
      show.disabled = true; transcript.textContent = "会話文字を読み込み中です。";
      try {
        const response = await fetch(`/reception-transcript/${encodeURIComponent(record.call_record_id)}`, {cache: "no-store"});
        if (!response.ok) throw new Error("unavailable");
        const data = await response.json();
        if (data.call_record_id !== record.call_record_id || !Array.isArray(data.fragments)) throw new Error("identity");
        if (data.status === "unavailable") { transcript.textContent = "この通話の全文記録はありません（旧履歴を含む）。"; return; }
        const note = document.createElement("p"), pre = document.createElement("pre"), turns = [];
        note.textContent = `${data.status === "saved" ? "保存された会話文字" : "保存未完了・欠落の可能性あり"}。発信者はSTT、AIは生成文字です。実際の発声や受聴を証明しません。`;
        for (const part of data.fragments) {
          if (!part || !["caller", "assistant"].includes(part.speaker) || typeof part.text !== "string") throw new Error("fragment");
          let turn = turns[turns.length - 1];
          if (!turn || turn.speaker !== part.speaker || turn.segment !== part.ai_segment_id ||
              turn.late !== part.received_after_gate || part.start_ms - turn.end > 1800) {
            turn = {speaker: part.speaker, segment: part.ai_segment_id, late: part.received_after_gate,
              start: part.start_ms, end: part.end_ms, text: ""}; turns.push(turn);
          }
          turn.text += part.text; turn.end = Math.max(turn.end, part.end_ms);
        }
        const clock = ms => Number.isFinite(ms) ? `${Math.floor(ms / 60000)}:${(ms % 60000 / 1000).toFixed(1).padStart(4, "0")}` : "時刻未取得";
        pre.className = "history-transcript";
        pre.textContent = turns.map(turn => `[${clock(turn.start)}–${clock(turn.end)}] ${turn.speaker === "caller" ? "発信者STT" : "AI生成文字"}${turn.late ? "（停止・交代後の遅着）" : ""}\n${turn.text}`).join("\n\n") || "会話文字は記録されていません。";
        transcript.replaceChildren(note, pre);
      } catch (_) { transcript.textContent = "会話文字の読出しは未確認です。"; }
      finally { show.disabled = false; }
    });
    const evidenceDetails = document.createElement("details"), evidenceTitle = document.createElement("summary"), evidenceText = document.createElement("pre");
    evidenceTitle.textContent = "確認の根拠";
    const labels = {name: "氏名", purpose: "用件", callback: "折り返し先"};
    const evidenceLines = Object.entries(record.confirmations || {}).map(([field, evidence]) => {
      const semantic = evidence.output_state === "llm-semantic";
      const questionLabel = semantic && !evidence.question_spans?.length ? "確認対象（Lunaの解釈）" : "AI生成文字";
      const output = semantic ? "確認方式: Lunaの意味判断（音声送出・受聴は未検証）" :
        `送出区間: ${evidence.output_first}–${evidence.output_last}`;
      return `${labels[field] || field}（revision ${evidence.revision}）\n${questionLabel}: ${evidence.question}\n発信者STT: ${evidence.answer}\n${output}`;
    });
    evidenceText.className = "history-confirmation";
    evidenceText.textContent = evidenceLines.length ? `${evidenceLines.join("\n\n")}\n\n送出の観測は相手の受聴の証明ではありません。` : "保存された確認根拠はありません。";
    evidenceDetails.append(evidenceTitle, evidenceText);
    labelControl.append(select); li.append(time, text, labelControl, save, evidenceDetails, show, transcript); return li;
  });
  const legacy = records.filter(r => !ids.has(r.id)).slice().reverse().map(record => {
    const li = document.createElement("li"), time = document.createElement("strong"), text = document.createElement("p");
    time.textContent = `このブラウザで保存: ${record.observedAt}`;
    text.textContent = record.summary;
    li.append(time, text); return li;
  });
  $("history-list").replaceChildren(...stored, ...legacy);
  $("history-status").textContent = `サーバー: ${serverHistoryState} / ブラウザのみ: ${legacy.length}件（重複はサーバーを表示）${browserUnavailable ? " / ブラウザ内履歴は保存・読出し未確認。終了結果を控えてください。" : ""}`;
  $("history-action-status").textContent = historyNotice;
  $("history-refresh").disabled = historyBusy;
}
function updateReceptionHistory(summary, text) {
  let records = [], browserUnavailable = false;
  try {
    records = receptionHistory();
    const id = summary?.identifiers?.call_record_id;
    if (summary && (typeof id !== "string" || !id)) throw new Error("missing call identity");
    if (id && !records.some(record => record.id === id)) {
      const next = [...records, {id, observedAt: new Date().toISOString(), summary: text}];
      localStorage.setItem(receptionHistoryKey, JSON.stringify(next));
      records = next;
    }
  } catch (_) {
    browserUnavailable = true;
  }
  // Legacy browser storage is independent of the server's saved receipts.
  renderReceptionHistory(records, browserUnavailable);
}
async function refreshReceptionHistory({preserveDrafts = false, refreshKey = null} = {}) {
  if (historyBusy) return;
  const serial = ++serverHistoryRequest;
  if (refreshKey !== null) { historyReadKey = refreshKey; historyReadSerial = serial; }
  try {
    const response = await fetch("/reception-history", {cache: "no-store"});
    if (!response.ok) throw new Error("unavailable");
    const data = await response.json();
    if (!Array.isArray(data.records) || data.records.some(r => !r || typeof r.call_record_id !== "string" ||
        !Object.hasOwn(handlingNames, handlingOf(r).status) || !Number.isSafeInteger(handlingOf(r).revision))) throw new Error("invalid history");
    if (serial !== serverHistoryRequest) return;
    const recovering = historyNeedsRefresh;
    if (preserveDrafts && !recovering) {
      const previous = new Map(serverReceptionRecords.map(r => [r.call_record_id, handlingOf(r).revision]));
      for (const record of data.records) {
        if (previous.get(record.call_record_id) !== handlingOf(record).revision) historyDrafts.delete(record.call_record_id);
      }
    } else historyDrafts.clear();
    serverReceptionRecords = data.records;
    historyNeedsRefresh = false;
    if (refreshKey !== null) historyRefreshKey = refreshKey;
    if (!preserveDrafts) historyRenderKey = "";
    if (recovering) historyNotice = "最新の保存内容を読み込みました。内容を確認してから変更できます。";
    serverHistoryState = `${data.records.length}件${data.last_write_status === "failed" ? " / 直近の保存は失敗・終了結果を控えてください" : ""}`;
  } catch (_) {
    if (serial !== serverHistoryRequest) return;
    serverReceptionRecords = [];
    historyNeedsRefresh = true;
    serverHistoryState = "読出し未確認・保存先を確認してください";
  } finally {
    if (historyReadSerial === serial) historyReadKey = null;
  }
  updateReceptionHistory();
}
async function setReceptionHandling(record, status) {
  if (historyBusy || historyNeedsRefresh || !Object.hasOwn(handlingNames, status)) return;
  const expected = handlingOf(record).revision;
  historyBusy = true; historyNotice = "対応状況を保存中です。"; ++serverHistoryRequest;
  updateReceptionHistory();
  try {
    const reply = await new Promise((resolve, reject) => {
      const ws = new WebSocket(`${location.protocol === "https:" ? "wss:" : "ws:"}//${location.host}/history-control`);
      let finished = false;
      const finish = (callback, value) => { if (finished) return; finished = true; clearTimeout(timer); ws.close(); callback(value); };
      const timer = setTimeout(() => finish(reject, new Error("timeout")), 8000);
      ws.onopen = () => ws.send(JSON.stringify({action: "set-handling", call_record_id: record.call_record_id, status, expected_revision: expected}));
      ws.onmessage = event => { try { finish(resolve, JSON.parse(event.data)); } catch (_) { finish(reject, new Error("invalid response")); } };
      ws.onerror = ws.onclose = () => finish(reject, new Error("connection lost"));
    });
    if (!reply.ok) throw new Error(reply.error === "conflict" ? "conflict" : "unconfirmed");
    if (reply.record?.call_record_id !== record.call_record_id || reply.record?.handling?.status !== status ||
        reply.record?.handling?.revision !== expected + 1) throw new Error("invalid response");
    serverReceptionRecords = serverReceptionRecords.map(r => r.call_record_id === record.call_record_id ? reply.record : r);
    historyDrafts.delete(record.call_record_id);
    historyNotice = `人の対応状況を「${handlingNames[status]}」として保存しました。`;
  } catch (failure) {
    historyNeedsRefresh = true;
    historyNotice = failure.message === "conflict" ? "別の画面で変更されています。最新の履歴を読み込み、内容を確認してください。" :
      "保存結果は未確認です。最新の履歴を読み込み、内容を確認してから再試行してください。";
  } finally {
    historyBusy = false;
    updateReceptionHistory();
  }
}
$("history-refresh").addEventListener("click", refreshReceptionHistory);
updateReceptionHistory();
refreshReceptionHistory();
function syntheticAudioMode(scenario) { return scenario === "speech" ? "speech" : "synthetic"; }
function discardSyntheticAudio() {
  if (["synthetic", "speech"].includes(audioMode)) {
    releaseAudio();
    message("試験素材が変わったため合成音声を解放しました。もう一度準備してください。");
  }
}
async function observePendingAction(serial) {
  if (!connected || !pending || serial !== actionSerial) return;
  try {
    const response = await fetch("/status", {cache: "no-store"});
    if (response.ok) {
      const status = await response.json();
      if (connected && pending && serial === actionSerial) render(status);
    }
  } catch (_) { /* The control connection reports disconnection separately. */ }
  if (connected && pending && serial === actionSerial) setTimeout(() => observePendingAction(serial), 200);
}
function send(action, extra = {}) {
  if (!connected || pending) return;
  pendingAction = {action, text: action === "proxy-cancel" ? $("private-proxy-input").value : extra.text,
                   binding: lastStatus?.binding && {...lastStatus.binding}};
  pending = true; render(lastStatus);
  control.send(JSON.stringify({action, ...extra, ...(lastStatus?.binding || {})}));
  // Observe actual startup before enabling stop; a separate stop must not
  // overtake a start request that the server hasn't received yet.
  observePendingAction(++actionSerial);
}
function renderConversation(s) {
  const view = s.transcript, binding = s.binding;
  $("conversation").hidden = !view || !binding;
  if (!view || !binding) { transcriptIdentity = null; transcriptMinimumRevision = 0; return; }
  const identity = `${view.call_record_id}/${view.connection_generation}`;
  if (identity !== transcriptIdentity) { transcriptIdentity = identity; transcriptMinimumRevision = 0; }
  if (view.revision < transcriptMinimumRevision) return; // An older control status was already in flight.
  transcriptMinimumRevision = view.revision;
  const groups = [];
  for (const part of view.fragments) {
    const previous = groups.at(-1);
    if (previous && previous.speaker === part.speaker && previous.segment === part.ai_segment_id &&
        previous.parts.at(-1).arrival_sequence + 1 === part.arrival_sequence) previous.parts.push(part);
    else groups.push({speaker: part.speaker, segment: part.ai_segment_id, parts: [part]});
  }
  const list = $("conversation-list"), previousScroll = list.scrollTop;
  const following = list.scrollHeight - list.clientHeight - previousScroll < 24;
  list.replaceChildren(...groups.map((group, index) => {
    const li = document.createElement("li"), label = document.createElement("span"), bubble = document.createElement("span");
    const first = group.parts[0], ms = typeof first.start_ms === "number" ? `約 ${(first.start_ms / 1000).toFixed(1)}秒` : "時刻未確認";
    li.className = group.speaker; li.dataset.groupId = `${identity}/${group.segment}/display-${index}`;
    li.dataset.groupStart = first.arrival_sequence; li.dataset.segment = group.segment;
    label.className = "conversation-label"; label.textContent = `${group.speaker === "caller" ? "発信者 · 認識入力" : "AI · 生成発話"} / ${ms} / AI区間`;
    bubble.className = "conversation-bubble";
    for (const part of group.parts) {
      const fragment = document.createElement("span"); fragment.dataset.sequence = part.arrival_sequence;
      fragment.dataset.fragmentId = `${group.segment}/${part.arrival_sequence}`;
      if (part.start_ms != null) fragment.dataset.startMs = part.start_ms;
      if (part.end_ms != null) fragment.dataset.endMs = part.end_ms;
      fragment.textContent = part.text; bubble.append(fragment);
    }
    li.append(label, bubble); return li;
  }));
  list.scrollTop = following ? list.scrollHeight : previousScroll;
  $("conversation-empty").hidden = view.fragments.length > 0;
  const archiveStatus = {open: "受信文字を記録中", saved: "受信文字の記録を保存", failed: "会話文字の保存失敗", incomplete: "会話文字の保存は未完了", "not-attempted": "会話文字の記録なし"}[s.transcript_save] || "会話文字の保存状態未確認";
  $("conversation-meta").textContent = `受信 ${view.received_count}件 / 表示 ${view.fragments.length}件（最大${view.capacity}件の保持窓） / 交代・停止後の遅着 ${view.late_count}件はこの窓に含めません。 / ${archiveStatus}`;
  $("clear-transcript").disabled = !setupToken || setupBusy || !connected;
}
function render(s) {
  if (!s) return;
  const previousState = lastStatus?.state;
  lastStatus = s;
  const incoming = s.entrypoint === "incoming";
  const live = incoming && s.incoming_mode === "live";
  const injected = live && s.connector_kind === "injected-test";
  // A successful save remains "saved" through edits; confirmation can change
  // the state without incrementing its revision. Observe both, not just save/end.
  const receipt = s.history_save && s.history_save !== "not-attempted" ? [s.fields, s.field_revisions] : null;
  const refreshKey = JSON.stringify([s.binding?.call_record_id, s.history_save, !!s.summary, receipt]);
  if (refreshKey !== historyRefreshKey && refreshKey !== historyReadKey && !historyBusy && !historyNeedsRefresh) {
    refreshReceptionHistory({preserveDrafts: true, refreshKey});
  }
  renderConversation(s);
  const proxy = s.private_proxy, identity = s.binding && `${s.binding.call_record_id}/${s.binding.connection_generation}`;
  if (identity !== proxyIdentity || s.binding?.owner !== "ai" || ["ended", "fault", "handoff-failed"].includes(s.state)) {
    $("private-proxy-input").value = "";
    proxyIdentity = identity;
  }
  $("private-proxy").hidden = !incoming || !proxy;
  const proxyReady = connected && !pending && proxy?.available && s.binding?.owner === "ai" && s.state === "mock-ai";
  $("private-proxy-input").disabled = !proxyReady;
  $("private-proxy-send").disabled = !proxyReady || (!$("private-proxy-input").value.trim() && proxy.state !== "pending");
  $("private-proxy-stage").disabled = !proxyReady || !$("private-proxy-input").value.trim();
  $("private-proxy-hold").disabled = !proxyReady;
  $("private-proxy-cancel").disabled = !proxyReady || proxy.state === "idle";
  const proxyStates = {idle: "指示はまだありません。", pending: "未送信の指示を保留中。送るか取消できます。",
    sent: "Responsesへの送信を要求しました。意味判断・発話・相手の聴取は未確認です。",
    ready: "判断を受け取りました。発話の送出は未確認です。", requested: "伝える内容の発話を要求しました。実際の送出・聴取・相手の了承は未確認です。",
    holding: "発話を保留中です。すでに届いた音声は取り消せません。", clarify: "指示の意味を確認できません。書き直してください。",
    failed: "指示の意味判断を完了できませんでした。発話は保留中です。書き直して再試行できます。",
     cancelled: "指示を取消しました。発話は保留中です。意味判断が始まっていた場合、その処理の取消は未確認です。", uncertain: "送信済みの処理は取消を確認できません。発話の保留を維持します。",
     waiting: "新しい指示の判断は受け取りました。以前の音声を区別できないため、発話はまだ要求していません。",
     reviewing: "新しい発話を要求し、音声区間を現在の指示と照らして審査中です。送出・聴取・了承は未確認です。",
     "not-sent": "審査できた音声を時間内に送れませんでした。次の指示、終話、有人交代を選べます。",
     "media-sent": "審査した音声の一部を媒体へ送出しました。続くAI音声は保留中で、次の指示を送れます。相手の聴取や了承は未確認です。",
     frozen: "AI区間は停止しました。", unavailable: "この通話では非公開指示を利用できません。設定と費用計画を確認してください。取消後の音声復帰は未完成です。"};
  const proxyMessage = proxy?.state === "reviewing" && proxy.media_sent
    ? "審査した音声の一部を媒体へ送出し、続く区間を審査中です。相手の聴取や了承は未確認です。"
    : (proxyStates[proxy?.state] || proxyStates.unavailable);
  $("private-proxy-status").textContent = proxyMessage + (proxy?.recovery_capable ? " 同じsessionへの反射接続を観測。" : "") + (proxy?.reflected_audio_after_dispatch ? " この指示の発話要求後に反射PCMを観測（内容や生成元の証明ではありません）。" : "") + (proxy?.uncertain ? (proxy.recovery_capable ? " 以前の音声の送出状況は不明で、既送出分は取り消せません。" : " 過去の送信の完了が不明なため、このAI区間では自動再開できません。") : "");
  const external = !!s.external_caller;
  $("listen-box").hidden = !s.local_caller || external;
  $("listen").disabled = !s.local_caller || external || s.binding?.owner !== "ai" || !["greeting", "mock-ai"].includes(s.state);
  $("external-box").hidden = !external;
  if (external) {
    const c = s.external_caller.counts || {};
    const state = s.external_caller.ready ? "adapter接続あり。媒体準備・Dots接続・聴取は別途確認が必要です。" : s.external_caller.available ? "外部PCM接続待ち。未接続ではAIを開始しません。" : "外部PCMは未接続または終了。";
    $("external-status").textContent = `${state} 入力/返答転送 ${c.input_forwarded || 0}/${c.output_forwarded || 0}、超過破棄 ${c.input_overflow || 0}/${c.output_overflow || 0}、期限切れ ${c.input_stale || 0}/${c.output_stale || 0} frame。`;
  }
  const sameCaller = callerBinding && s.binding?.call_record_id === callerBinding.call_record_id &&
    s.binding?.connection_generation === callerBinding.connection_generation;
  if (callerBinding && (!sameCaller || !external || ["ended", "fault"].includes(s.state))) releaseCaller();
  $("caller-microphone").disabled = !browserCallerSelected || !s.external_caller?.available || !!callerBinding || !!audio;
  $("mode-tag").textContent = live ? (injected ? "LIVE入口 · ローカル試験・非課金" : "LIVE入口 · 実API接続要求") : "LOCAL PoC · 非課金";
  $("local-note").innerHTML = live ? (injected ? "外線発信なし<br>ローカル試験connector<br>音声ファイル保存なし" : "外線発信なし<br>実API接続要求・課金あり得る<br>音声ファイル保存なし") : "外線発信なし<br>OpenAI接続なし<br>音声ファイル保存なし";
  $("mode-notice").textContent = live ? (injected ? "Live入口をローカル試験connectorで検査中。実API・人の聴取は未検証です。" : "本人が明示したLive試験。実APIへの接続と別backendには費用が生じ得ます。実機・人の聴取は未検証です。") : "実電話・実AIの受付ではありません。合成媒体と架空データによる実験です。";
  $("phone-detail").textContent = incoming ? "実Asterisk · 指定された着信入口" : "実Asterisk · 外線未接続";
  $("ai-kind").textContent = live ? "Live入口" : "模擬AI";
  $("step-ai").textContent = live ? "AI応対" : "模擬AI応対";
  const humanLabel = live ? (["speech", "synthetic"].includes(s.human.mode) ? "人側応対（模擬音声）" : "人側応対") : "模擬人間応対";
  $("step-human").textContent = humanLabel;
  $("audio-note").textContent = live ? "合成音声ならマイク許可なしで試せます。任意のマイクは明示操作と許可が必要です。交代後の入力はこの着信の相手へ流れます。" : "合成音声ならマイク許可なしで試せます。マイクは任意で、ヘッドホンを使ってください。入力はローカル模擬通話にだけ流れます。";
  $("phone-kind").textContent = incoming ? (s.incoming_technology === "Local" ? "ローカル模擬着信" : `${s.incoming_technology} 着信`) : "模擬SIP";
  $("reception-kind").textContent = incoming ? (live ? (s.reception_mode === "responses" ? (injected ? "（ローカル模擬Responses提案・Rust状態）" : "（Responses提案・Rust状態）") : "（構造化受付は未接続）") : "（模擬backend提案・Rust状態）") : "（架空テキスト投入）";
  $("reception-note").textContent = live ? "受付状態は未確認や誤りを含み得ます。有人区間の録音・文字起こしはしません。" : "音声認識・実AIの結果ではありません。確認待ち・訂正・辞退の状態を試します。有人区間の録音・文字起こしはしません。";
  $("hangup-note").textContent = incoming ? "終話＝対象channelの終了を観測。PJSIPのBYE応答は受入側では未観測。試験停止は自分の単回受入を中断します。" : "終話＝BYE応答を確認。試験停止＝処理中も自分の試験通話を中断。どちらもconsoleサーバーは残ります。";
  if (incoming && s.scenario) {
    $("scenario").value = s.scenario;
    $("scenario-hint").textContent = live ? "合成音声を選ぶ場合の人側試験素材です。" : "着信runnerが選択した日本語合成発話。文字はmock由来です。";
  }
  if (!["idle", "ended", "fault"].includes(s.state) && ["synthetic", "speech"].includes(audioMode) && audioMode !== syntheticAudioMode(s.scenario)) discardSyntheticAudio();
  const humanDisconnected = s.state === "human" && !s.human.ready;
  const preparationUnconfirmed = s.state === "mock-ai" && s.handoff.startsWith("準備未確認");
  $("call-state").textContent = humanDisconnected ? "人側の音声が切断" : preparationUnconfirmed ? "交代準備の結果は未確認" : live && s.state === "starting" ? "着信を準備中" : live && s.state === "mock-ai" ? "AI応対" : live && s.state === "human" ? humanLabel : stateNames[s.state] || s.state;
  $("state-dot").className = "dot " + (humanDisconnected || preparationUnconfirmed || ["fault", "handoff-failed"].includes(s.state) ? "fault" : ["idle", "ended"].includes(s.state) ? "" : "active");
  $("handoff-status").textContent = humanDisconnected ? "媒体切断・AIへ自動復帰しない" : s.handoff.startsWith("成功") ? (live ? "交代：媒体切替を観測" : "模擬交代：媒体切替PASS") : s.handoff;
  $("handoff-detail").textContent = s.old_ai_gated ? `旧AI経路停止 / session: ${s.ai_finalization} / 聴取未確認` : "操作の受理と媒体観測を分離";
  $("audio-status").textContent = s.human.ready ? (s.human.mode === "speech" ? "合成発話・準備済み" : s.human.mode === "synthetic" ? "合成トーン・準備済み" : "マイク・準備済み") : (audio ? "準備中 / 切断" : audioReleased ? "ブラウザ音声解除済み" : "未準備");
  $("ai-detail").textContent = (!incoming && ["idle", "ended", "fault"].includes(s.state) ? "次回: " : "") + s.ai;
  $("audio-detail").textContent = s.human.ready ? "媒体フレーム観測 / 聴取品質未検証" : "マイクは明示操作でのみ取得";
  $("asterisk").textContent = s.asterisk ? "稼働" : "停止";
  $("rust").textContent = s.rust ? "稼働" : "停止";
  $("media").textContent = s.ai_packets || s.human.to_browser ? "フレーム観測" : "未観測";
  $("rx").textContent = s.human.to_browser; $("tx").textContent = s.human.from_browser; $("played").textContent = s.human.played_frames;
  for (const name of ["name", "purpose", "callback"]) $("field-" + name).textContent = s.fields[name];
  const active = !["idle", "ended", "fault"].includes(s.state);
  $("scenario").disabled = active || pending;
  $("start").disabled = incoming || !connected || pending || active;
  $("handoff").disabled = !connected || pending || s.state !== "mock-ai";
  $("handoff").textContent = s.state === "human" ? (live ? "交代済み" : "模擬交代済み") : (live ? "人側へ交代" : "人相当へ模擬交代");
  $("handoff").title = s.state === "human" ? "交代は一方向です。二重交代やAIへの自動復帰はしません。" : "人相当のブラウザ音声を準備してから媒体を切り替えます。";
  $("hangup").disabled = !connected || pending || !active;
  $("stop").disabled = !connected || !active;
  $("example").disabled = $("correction").disabled = incoming || !connected || pending || s.state !== "mock-ai";
  document.querySelectorAll("[data-step]").forEach(el => el.classList.toggle("active", !preparationUnconfirmed && el.dataset.step === s.state));
  const events = s.events.slice().reverse();
  if ($("timeline").dataset.serial !== String(events[0]?.id)) {
    $("timeline").replaceChildren(...events.map(e => {
      const li = document.createElement("li"), t = document.createElement("time"), k = document.createElement("strong"), text = document.createElement("span");
      t.textContent = e.time; k.textContent = e.kind; text.textContent = e.text;
      li.append(t, k, text); return li;
    }));
    $("timeline").dataset.serial = String(events[0]?.id);
  }
  if (["ended", "fault"].includes(s.state) && previousState !== s.state && audioMode) releaseAudio();
  if ((["ended", "fault"].includes(s.state) || s.binding?.owner === "human") && listenAudio) releaseListen();
  $("result").hidden = !s.summary;
  if (s.summary) {
    const end = s.summary.channel_observation ? `対象channel終話: ${s.summary.channel_observation.ended ? "観測" : "未確認"}` : `SIP BYE: ${s.summary.sip_bye_confirmed ? "200確認" : "未確認"}`;
    const transport = live ? (injected ? "Live入口・ローカル試験connector" : "Live入口・実API接続要求") : (s.summary.mock_transport === "websocket" ? "実ローカルWebSocket mock" : "メモリ内mock");
    $("result-summary").textContent = `${transport} / ${s.summary.end_reason} / ${end} / 旧AI経路: ${s.summary.old_ai_gated ? "停止" : "未確認"} / ${live ? "session" : "mock session"}: ${s.summary.ai_finalization} / 聴取未確認 / 氏名: ${s.summary.fields.name} / 用件: ${s.summary.fields.purpose} / 折り返し先: ${s.summary.fields.callback}`;
    updateReceptionHistory(s.summary, $("result-summary").textContent);
  }
  renderJourney(s);
}

// A projection of the existing state, not a second call/authorization machine.
function renderJourney(s = lastStatus) {
  const active = !!s && !["idle", "ended", "fault"].includes(s.state);
  const incoming = s?.entrypoint === "incoming";
  const liveSelection = $("api-mode").value === "live";
  const humanDisconnected = s?.state === "human" && !s.human.ready;
  const preparationFailed = s?.state === "mock-ai" && s.handoff.startsWith("準備失敗");
  const preparationUnconfirmed = s?.state === "mock-ai" && s.handoff.startsWith("準備未確認");
  const canTry = !!s && !incoming && connected && !pending && !active && setupPhase === "idle" && !setupBusy && !liveSelection;
  $("start").disabled = !canTry;
  $("start").classList.toggle("primary", canTry);
  document.body.dataset.callActive = String(active);
  let state = "実際の電話は、まだ受け付けていません";
  let next = "まず「非課金で試す」で操作を体験できます。電話・APIキー・マイクは不要です。";
  let reason = "合成音と架空データのお試しです。実AIには接続せず、料金はかかりません。";
  let target = "#phone-setup", label = "電話の準備状況を見る";
  if (!connected) {
    state = "画面との接続を確認できません";
    next = "ローカル画面を開き直してください。通話が終わったとは限らないため、状態の確認が必要です。";
    reason = "接続が戻るまで開始できません。";
  } else if (active) {
    state = s.state === "handoff-failed" ? "交代未成立・AIは停止中です" : s.state === "human" ? "人側へ交代済みです" : s.state === "mock-ai" ? (incoming && s.incoming_mode === "live" ? "AIが応対中（試験）" : "模擬AIが応対中です") : "試験の準備・処理中です";
    next = s.state === "handoff-failed" ? "AIへは自動復帰しません。通話の状態を確認し、終話または試験停止を選んでください。" : "通話・会話と預かった用件を確認できます。通常の終話と、準備中も使える試験停止は別の操作です。";
    if (humanDisconnected) {
      state = "人側の音声が切断しています・AIは停止したままです";
      next = "AIへは自動復帰しません。こちらの音声を再準備して確認するか、終話または試験停止を選んでください。";
    } else if (preparationUnconfirmed) {
      state = "交代準備の結果を確認できません・交代は実行していません";
      next = "通話の状態を確認し、もう一度交代するか終話してください。";
    } else if (preparationFailed) {
      state = "交代の準備に失敗しました・元のAI応対を維持しています";
      next = s.human.ready ? "こちらの音声は準備済みです。もう一度交代してください。" : "交代は成立していません。下の「合成音声を準備」で音声を用意し、もう一度交代してください。";
    }
    reason = "試験が動作中のため、二重に開始できません。";
    target = "#call-panel"; label = "通話と停止操作へ";
  } else if (pending || setupBusy || ["starting", "running", "stopping"].includes(setupPhase)) {
    state = "操作を処理しています";
    next = "二重に押さず、状態の更新をお待ちください。動作中の試験は設定欄から停止できます。";
    reason = "処理中は別の試験を開始できません。";
    target = "#api-panel"; label = "試験の状態・停止へ";
  } else if (setupPhase === "finished" || s?.state === "fault" || setupFailure) {
    state = setupFailure || s?.state === "fault" ? "操作・試験を完了できませんでした" : "試験が終了しました";
    next = setupFailure ? "AI設定の入力と確認項目を見直してください。有料開始の停止は入力し直すだけでは解除されません。" : "終了結果を確認してください。実API試験は設定欄で結果を確認してから戻れます。";
    target = setupFailure || setupPhase === "finished" ? "#api-panel" : s?.summary ? "#result" : "#call-panel"; label = "結果と次の対処を見る";
    if (setupPhase === "finished") reason = "単回試験の結果が残っています。AI設定で「終了結果を確認して戻る」を選んでください。";
  } else if (liveSelection || setupPhase !== "idle" || incoming) {
    state = setupPhase === "prepared" ? "設定確認済み・まだ接続していません" : "実AI試験の準備が必要です";
    next = "AI設定で不足条件と開始できない理由を確認してください。実API開始は別の明示操作です。";
    reason = "実AI設定中はここから模擬試験を開始しません。非課金に戻すには「3. 試す」を選んでください。";
    target = "#api-panel"; label = "AIの設定・不足条件を見る";
  } else if (s?.state === "ended") {
    state = "お試しが終了しました・実電話は受付していません";
    next = "預かった用件と終了結果を確認できます。必要ならもう一度、非課金で試せます。";
    target = "#result"; label = "終了結果を見る";
  }
  $("journey-state").textContent = state;
  $("journey-next").textContent = next;
  $("try-reason").textContent = reason;
  $("journey-link").href = target; $("journey-link").textContent = label;
  $("handoff-reason").textContent = !connected ? "画面を再接続してください。" : pending ? "操作の完了を待ってください。" : humanDisconnected ? "音声が切断しています。音声を再準備して確認するか終話してください。AIへは自動復帰しません。" : s?.state === "human" ? "交代済みです。AIへは自動復帰しません。" : s?.state !== "mock-ai" ? "AI応対中に使えます。" : preparationUnconfirmed ? "準備応答は未確認です。通話の状態を確認して再試行または終話してください。" : !s.human.ready ? "先に下の「合成音声を準備」。未準備の交代要求は拒否されます。" : "こちらの音声は準備済みです。交代するとAIへの送信を止めます。";
  $("hangup-reason").textContent = !active ? "通話が始まると使えます。" : pending ? "操作の完了を待つか、試験停止を選んでください。" : "この通話を通常の手順で終了します。";
  $("stop-reason").textContent = !active ? "動作中の試験はありません。" : "準備中・処理中も自分の試験を中断できます。";
}

function openDestination(link) {
  const target = document.querySelector(link.getAttribute("href"));
  if (target?.tagName === "DETAILS") target.open = true;
}
for (const id of ["goal-phone", "goal-ai", "goal-reception", "journey-link", "api-details-link"]) $(id).addEventListener("click", () => openDestination($(id)));
$("goal-try").addEventListener("click", () => {
  if (setupPhase === "idle" && !setupBusy) {
    $("api-mode").value = "mock"; $("api-key").value = ""; $("api-fields").hidden = true;
    setupRender({phase: setupPhase});
  } else {
    $("api-panel").open = true;
    message("動作中の試験または準備を先に停止・取消し、終了結果を確認して戻ってください。");
  }
});
async function releaseListen() {
  ++listenSerial;
  listenNode?.port.postMessage({type: "stop"}); listenNode?.disconnect(); listenNode = null;
  const ws = listenAudio; listenAudio = null; ws?.close();
  const old = listenContext; listenContext = null;
  if (old && old.state !== "closed") await old.close();
  $("listen-stop").disabled = true;
  $("listen-status").textContent = "再生停止（聴取未確認）";
}
async function releaseCaller() {
  ++callerSerial;
  callerNode?.port.postMessage({type: "stop"}); callerNode?.disconnect(); callerNode = null;
  callerStream?.getTracks().forEach(track => track.stop()); callerStream = null;
  callerSource?.disconnect(); callerSource = null;
  const ws = callerAudio; callerAudio = null; ws?.close(); callerBinding = null;
  const old = callerContext; callerContext = null;
  if (old && old.state !== "closed") await old.close();
  $("caller-stop").disabled = true;
  $("caller-status").textContent = "発信者マイクを解除しました。接続・聴取の成否は別途確認してください。";
}
async function prepareCaller() {
  if (!browserCallerSelected || callerBinding || audio || !lastStatus?.external_caller?.available) return;
  const serial = ++callerSerial;
  const binding = callerBinding = {call_record_id: lastStatus.binding.call_record_id,
    connection_generation: lastStatus.binding.connection_generation};
  $("caller-microphone").disabled = true;
  try {
    const ctx = callerContext = new AudioContext();
    await ctx.resume();
    if (ctx.state !== "running") throw new Error("caller audio context unavailable");
    await ctx.audioWorklet.addModule("/audio-worklet.js");
    if (serial !== callerSerial) return;
    const acquired = await navigator.mediaDevices.getUserMedia({audio: {channelCount: 1, echoCancellation: true, noiseSuppression: true}, video: false});
    if (serial !== callerSerial) { acquired.getTracks().forEach(track => track.stop()); return; }
    callerStream = acquired; callerSource = ctx.createMediaStreamSource(acquired);
    const node = callerNode = new AudioWorkletNode(ctx, "denwamate-audio", {numberOfInputs: 1, numberOfOutputs: 1, outputChannelCount: [1], processorOptions: {mode: "microphone"}});
    node.port.postMessage({type: "gain", value: Number($("volume").value)});
    const ws = callerAudio = new WebSocket(`ws://${location.host}/external-caller`); ws.binaryType = "arraybuffer";
    callerStats.inputFrames = callerStats.outputFrames = callerStats.playedFrames = 0;
    let serverClock = null, browserClock = null;
    node.port.onmessage = ({data}) => {
      if (serial !== callerSerial || ws.readyState !== WebSocket.OPEN || serverClock === null) return;
      if (data.type === "played") { callerStats.playedFrames += data.frames; return; }
      if (data.type !== "input") return;
      const age = ctx.currentTime - data.capturedAt;
      if (!Number.isFinite(age) || age < 0 || age > 0.15 || ws.bufferedAmount > 640) return;
      const packet = new Uint8Array(328), stamp = serverClock + (performance.now() - browserClock) / 1000 - age;
      new DataView(packet.buffer).setFloat64(0, stamp); packet.set(new Uint8Array(data.pcm.buffer), 8); ws.send(packet); callerStats.inputFrames++;
    };
    ws.onopen = () => { if (serial === callerSerial) ws.send(JSON.stringify({type: "external-pcm", clock: "browser-v1", ...binding})); else ws.close(); };
    ws.onmessage = ({data}) => {
      if (serial !== callerSerial) return;
      if (typeof data === "string") {
        let event; try { event = JSON.parse(data); } catch (_) { releaseCaller(); return; }
        if (event.type === "stopped") { releaseCaller(); return; }
        if (event.type !== "ready" || event.rate !== 8000 || event.frame_samples !== 160 || !Number.isFinite(event.server_monotonic) || serverClock !== null) { releaseCaller(); return; }
        serverClock = event.server_monotonic; browserClock = performance.now();
        try { callerSource.connect(node); node.connect(ctx.destination); ws.send(JSON.stringify({type: "duplex-ready"})); }
        catch (_) { releaseCaller(); return; }
        $("caller-stop").disabled = false; $("caller-status").textContent = "発信者マイク接続中。実際の受聴は未確認です。";
      } else {
        if (serverClock === null || data.byteLength !== 328) { releaseCaller(); return; }
        const stamp = new DataView(data).getFloat64(0), age = serverClock + (performance.now() - browserClock) / 1000 - stamp;
        if (!Number.isFinite(age) || age < -0.05 || age > 0.25) return;
        const pcm = new Int16Array(data.slice(8)); node.port.postMessage({type: "audio", epoch: 0, pcm}, [pcm.buffer]); callerStats.outputFrames++;
      }
    };
    ws.onerror = () => { if (serial === callerSerial) $("caller-status").textContent = "発信者音声の接続に失敗しました。"; };
    ws.onclose = () => { if (callerAudio === ws) releaseCaller(); };
    acquired.getAudioTracks().forEach(track => track.addEventListener("ended", () => { if (serial === callerSerial) releaseCaller(); }, {once: true}));
  } catch (_) { if (serial === callerSerial) { await releaseCaller(); $("caller-status").textContent = "発信者マイクを準備できませんでした。"; } }
}
async function prepareListen() {
  await releaseListen();
  const serial = listenSerial, binding = {...(lastStatus?.binding || {})};
  try {
    const ctx = listenContext = new AudioContext();
    await ctx.resume();
    await ctx.audioWorklet.addModule("/audio-worklet.js");
    if (serial !== listenSerial) return;
    const node = listenNode = new AudioWorkletNode(ctx, "denwamate-audio", {numberOfInputs: 0, numberOfOutputs: 1, outputChannelCount: [1], processorOptions: {mode: "listen", diagnose: lastStatus?.connector_kind === "injected-test"}});
    node.port.postMessage({type: "gain", value: Number($("volume").value)});
    const ws = listenAudio = new WebSocket(`ws://${location.host}/trial-audio`); ws.binaryType = "arraybuffer";
    listenStats.frames = listenStats.played = 0; listenStats.sourceFeatures = [];
    node.port.onmessage = ({data}) => {
      if (serial !== listenSerial || data.type !== "played") return;
      listenStats.played += data.frames;
      if (data.sourceFeaturesBeforeGain) {
        listenStats.sourceFeatures.push(data.sourceFeaturesBeforeGain);
        if (listenStats.sourceFeatures.length > 600) listenStats.sourceFeatures.shift();
      }
    };
    ws.onopen = () => { if (serial === listenSerial) ws.send(JSON.stringify({type: "listen", ...binding})); };
    ws.onmessage = ({data}) => {
      if (serial !== listenSerial) return;
      if (typeof data === "string") {
        const event = JSON.parse(data);
        if (event.type === "ready") { node.port.postMessage({type: "reset", epoch: event.epoch}); node.connect(ctx.destination); $("listen-stop").disabled = false; $("listen-status").textContent = "再生処理中（聴取未確認）"; }
      } else {
        const epoch = new DataView(data).getUint32(0), pcm = new Int16Array(data.slice(4));
        node.port.postMessage({type: "audio", epoch, pcm}, [pcm.buffer]); listenStats.frames++;
      }
    };
    ws.onerror = () => { if (serial === listenSerial) $("listen-status").textContent = "再生接続に失敗しました"; };
    ws.onclose = () => { if (serial === listenSerial) releaseListen(); };
  } catch (_) { if (serial === listenSerial) { await releaseListen(); $("listen-status").textContent = "再生を準備できませんでした"; } }
}
async function releaseAudio() {
  const serial = ++audioSerial;
  audioReleased = true;
  audioMode = null;
  worklet?.port.postMessage({type: "stop"});
  stream?.getTracks().forEach(track => track.stop());
  stream = null; source?.disconnect(); source = null; worklet?.disconnect(); worklet = null;
  audio?.close(); audio = null;
  const old = context; context = null;
  if (old && old.state !== "closed") await old.close();
  if (serial !== audioSerial) return;
  if (!context && !audio) {
    $("audio-status").textContent = "ブラウザ音声解除済み";
    $("audio-detail").textContent = "AudioContext停止・入力track解放";
  }
  $("synthetic").disabled = $("microphone").disabled = false;
  $("audio-stop").disabled = true;
}
async function prepareAudio(mode) {
  if (callerBinding) { message("発信者マイクと受付側マイクは同じ画面で同時に使えません。"); return; }
  const scenario = lastStatus && !["idle", "ended", "fault"].includes(lastStatus.state) ? lastStatus.scenario : $("scenario").value;
  const binding = {...(lastStatus?.binding || {})};
  const browserMode = mode === "synthetic" ? syntheticAudioMode(scenario) : mode;
  const closing = releaseAudio();
  const serial = audioSerial;
  audioReleased = false;
  audioMode = browserMode;
  $("synthetic").disabled = $("microphone").disabled = true;
  try {
    await closing;
    if (serial !== audioSerial) return;
    $("synthetic").disabled = $("microphone").disabled = true;
    const preparedContext = context = new AudioContext();
    await preparedContext.resume();
    if (serial !== audioSerial) return;
    await preparedContext.audioWorklet.addModule("/audio-worklet.js");
    if (serial !== audioSerial) return;
    let fixture = null;
    if (browserMode === "speech") {
      const response = await fetch("/fixtures/operator.pcm");
      if (serial !== audioSerial) return;
      if (!response.ok) throw new Error("合成発話fixtureを取得できませんでした");
      fixture = new Int16Array(await response.arrayBuffer());
      if (serial !== audioSerial) return;
      if (!fixture.length || fixture.length > 96000) throw new Error("不正な合成発話fixtureです");
    }
    if (mode === "microphone") {
      const acquired = await navigator.mediaDevices.getUserMedia({audio: {channelCount: 1, echoCancellation: true, noiseSuppression: true}, video: false});
      if (serial !== audioSerial) { acquired.getTracks().forEach(track => track.stop()); return; }
      stream = acquired;
      source = preparedContext.createMediaStreamSource(stream);
    }
    stats.playedSourceFeatures = []; stats.postGainPeak = 0;
    worklet = new AudioWorkletNode(preparedContext, "denwamate-audio", {numberOfInputs: 1, numberOfOutputs: 1, outputChannelCount: [1], processorOptions: {mode: browserMode, fixture}});
    worklet.port.postMessage({type: "gain", value: Number($("volume").value)});
    audio = new WebSocket(`ws://${location.host}/audio`); audio.binaryType = "arraybuffer";
    const ws = audio, node = worklet;
    node.port.onmessage = ({data}) => {
      if (serial !== audioSerial || ws.readyState !== WebSocket.OPEN) return;
      if (data.type === "input") {
        if (ws.bufferedAmount > 16000) return;
        const packet = new Uint8Array(324); new DataView(packet.buffer).setUint32(0, data.epoch);
        packet.set(new Uint8Array(data.pcm.buffer), 4); ws.send(packet); stats.inputFrames++;
      } else if (data.type === "reset_ack") {
        ws.send(JSON.stringify(data)); stats.resets++;
      } else if (data.type === "played") {
        ws.send(JSON.stringify(data)); stats.playedFrames += data.frames;
        stats.postGainPeak = Math.max(stats.postGainPeak, data.postGainPeak || 0);
        if (data.sourceFeaturesBeforeGain) {
          stats.playedSourceFeatures.push(data.sourceFeaturesBeforeGain);
          if (stats.playedSourceFeatures.length > 600) stats.playedSourceFeatures.shift();
        }
      }
    };
    ws.onmessage = ({data}) => {
      if (serial !== audioSerial) return;
      if (typeof data === "string") {
        const event = JSON.parse(data);
        if (["ready", "reset"].includes(event.type)) node.port.postMessage({type: "reset", epoch: event.epoch});
      } else {
        const epoch = new DataView(data).getUint32(0), pcm = new Int16Array(data.slice(4));
        node.port.postMessage({type: "audio", epoch, pcm}, [pcm.buffer]); stats.outputFrames++;
      }
    };
    ws.onopen = () => {
      if (serial !== audioSerial) { ws.close(); return; }
      ws.send(JSON.stringify({type: "ready", mode: browserMode, rate: 8000, ...binding}));
      source?.connect(node); node.connect(preparedContext.destination);
      $("audio-stop").disabled = false;
      message(mode === "synthetic" ? "合成音声を準備しました。人への交代で媒体を試せます。" : "マイクをローカル試験用に準備しました。ヘッドホンを使ってください。");
    };
    ws.onerror = () => { if (serial === audioSerial) error("音声WebSocket接続に失敗しました"); };
    ws.onclose = () => { if (audio === ws) { error("音声接続が切断されました。AIへ自動復帰しません。"); releaseAudio(); } };
  } catch (e) { if (serial === audioSerial) { await releaseAudio(); error(e); } }
}
$("start").onclick = () => send("start", {scenario: $("scenario").value});
$("handoff").onclick = () => { releaseListen(); send("handoff"); };
$("hangup").onclick = () => send("hangup");
$("stop").onclick = () => {
  // A separate control connection keeps stop reachable during a pending action.
  const stop = new WebSocket(`ws://${location.host}/control`);
  const binding = {...(lastStatus?.binding || {})};
  stop.onopen = () => stop.send(JSON.stringify({action: "stop", ...binding}));
  stop.onmessage = ({data}) => { const e = JSON.parse(data); if (e.type === "result") { message(e.ok ? "試験停止を要求しました。端点の解放を待っています。" : e.error); stop.close(); } };
  stop.onerror = () => { error("停止要求を送信できませんでした"); stop.close(); };
};
$("example").onclick = () => send("reception", {scenario: "example"});
$("correction").onclick = () => send("reception", {scenario: "correction"});
$("private-proxy-input").oninput = () => render(lastStatus);
for (const [id, action] of [["private-proxy-send", "proxy-send"], ["private-proxy-stage", "proxy-stage"],
                            ["private-proxy-hold", "proxy-hold"], ["private-proxy-cancel", "proxy-cancel"]]) {
  $(id).onclick = () => send(action, {revision: lastStatus?.private_proxy?.revision,
                                      ...(["proxy-send", "proxy-stage"].includes(action) ? {text: $("private-proxy-input").value} : {})});
}
$("synthetic").onclick = () => prepareAudio("synthetic");
$("microphone").onclick = () => prepareAudio("microphone");
$("audio-stop").onclick = () => releaseAudio();
$("caller-microphone").onclick = () => prepareCaller();
$("caller-stop").onclick = () => releaseCaller();
window.addEventListener("pagehide", () => { releaseCaller(); });
$("listen").onclick = () => prepareListen();
$("listen-stop").onclick = () => releaseListen();
$("scenario").onchange = () => { $("scenario-hint").textContent = $("scenario").value === "speech" ? "発信者の名乗り・用件・訂正/辞退、固定の受付案内、人相当の挨拶。文字は別投入です。" : "発信者530 Hz / 模擬AI660 Hz / 合成人側900 Hz"; discardSyntheticAudio(); };
$("volume").oninput = () => { const value = Number($("volume").value); $("volume-value").textContent = Math.round(value * 100) + "%"; $("volume-note").textContent = value === 0 ? "0%：このブラウザの出力は無音です。送信媒体は停止しません。聴取は未確認です。" : "聴取は未確認。音量は控えめから。実ヘッドセット品質は未検証です。"; worklet?.port.postMessage({type: "gain", value}); listenNode?.port.postMessage({type: "gain", value}); callerNode?.port.postMessage({type: "gain", value}); };

// The setup channel is separate from call control and never puts a key in a
// URL, localStorage, diagnostic object, status message or rendered markup.
let setupSocket, setupToken = null, setupPhase = "idle", setupBusy = false, setupTestBackend = false, setupKeyState = "unavailable", setupBudget = null, setupFailure = false, setupPjsipBinding = null;
let dotsAudio = null, dotsCandidates = [], setupManaged = false, dotsActionError = "";
let budgetRecordsKey = "", budgetRecords = [], budgetMessage = "入力だけでは実APIを開始しません。";
let budgetDirty = false, budgetSubmittedForm = null;
const budgetInputs = ["budget-source", "budget-org", "budget-project", "budget-start", "budget-end", "budget-observed", "budget-amount",
  "budget-coverage-evidence", "budget-account-confirmed", "budget-history-included"];
function budgetFormFingerprint() {
  return JSON.stringify([budgetInputs.map(id => $(id).type === "checkbox" ? $(id).checked : $(id).value), budgetRecords.map(r => r.id)]);
}
function renderBudgetRecords(records) {
  const key = JSON.stringify(records);
  if (key === budgetRecordsKey) return;
  budgetRecordsKey = key; budgetRecords = records;
  const box = $("budget-records"); box.replaceChildren();
  if (!records.length) box.textContent = "追加試行は記録されていません。";
  records.forEach((record, index) => {
    const line = document.createElement("p"); line.className = "small";
    line.textContent = `追加試行${index + 1}：${record.status} / ${record.finalization}、開始 ${record.started || "未記録"}、終了 ${record.finished || "未記録"}`;
    box.append(line);
  });
}
const budgetReasons = {unreconciled: "公式額と過去分の包含を確認して照合してください。",
  prior_history_required: "過去の費用記録を引き継げていません。新規ゼロとして照合せず、Windows試験の手引きに従って観測を引き継いでください。",
  pending: "未完了の試行記録があります。プロセス終了と公式費用を確認し、開発者の復旧対応が必要です。金額入力では解除できません。",
  reconciliation_unconfirmed: "照合の保存または入力を確認できません。公式の対象・包含と期間を見直し、再度照合してください。",
  unreflected_unknown: "新しい試行の未反映分が評価できません。公式額への反映と終了を確認し、全試行を再照合してください。",
  termination_unconfirmed: "過去の終了が未確認です。公式観測は保存できますが、適用可能な費用計画がないため有料開始を停止します。",
  period_inadequate: "対象期間が試行を覆っていません。UTC期間を見直してください。",
  observed_conflict: "転記額または計画が既知の利用観測より小さく、照合できません。公式範囲と想定を見直してください。",
  plan_unconfirmed: "開発側の計画未確認です。公式額の不足とは別の問題です。開発側に計画と適用料金の確認を依頼してください。",
  stale: "照合から24時間を超えました。公式額を再確認してください。",
  settings_mismatch: "計画と今回の設定が一致していません。「取消・試験停止」で戻り、モデル・音声・経路・試験条件を確認してください。通常は会話300秒・usage420秒、短い技術試験は開始から120秒・usage120秒です。Dots用の計画では音声接続と手動確認も必要です。料金の再照合では設定の不一致は解消しません。",
  insufficient: "引当・次回見込み・余裕を含めると累積35米ドルを超えます。有料開始を停止します。",
  within_plan: "転記された公式観測額と想定上は計画内です。請求上限を保証しません。"};
function dotsRender() {
  const phase = dotsAudio?.phase || "idle", ready = !!setupToken && !setupBusy;
  const prepared = phase === "prepared", routed = phase === "routed", ownedPrepared = prepared && !dotsAudio?.claimable;
  $("dots-state").textContent = dotsActionError || dotsAudio?.reason || "音声経路は未準備です。";
  $("dots-prepare").disabled = !ready || setupPhase !== "idle" || !(phase === "idle" || (prepared && dotsAudio?.claimable));
  $("dots-prepare").textContent = prepared && dotsAudio?.claimable ? "1. 準備を引き継ぐ" : "1. 音声接続を準備";
  $("dots-release").disabled = !ready || phase === "idle";
  $("dots-scan").disabled = !ready || !ownedPrepared || dotsAudio?.desktop_armed === false;
  $("dots-stream").disabled = !ready || !ownedPrepared || !dotsCandidates.length;
  const selected = dotsCandidates.find(c => c.serial === $("dots-stream").value);
  $("dots-target-detail").textContent = selected?.binary ? `実行ファイル: ${selected.binary} / PID: ${selected.pid} / 音声: ${selected.name}` : "候補を選ぶと実行ファイルとプロセスを表示します。";
  $("dots-isolated").disabled = !ready || !ownedPrepared;
  $("dots-route").disabled = !ready || !ownedPrepared || !$("dots-stream").value || !$("dots-isolated").checked;
  $("dots-manual").disabled = !ready || !routed || dotsAudio?.manual_confirmed;
  $("dots-confirm").disabled = !ready || !routed || !$("dots-manual").checked || dotsAudio?.manual_confirmed;
  $("dots-ai").disabled = !ready || !routed || !dotsAudio?.manual_confirmed || setupPhase !== "idle";
  const d = dotsAudio?.devices;
  $("dots-devices").textContent = d ? `入力: ${d.caller}.monitor / 返答: ${d.return} / 仮想マイク: ${d.mic}（DenwaMate_Dots_microphone）` : "専用デバイスは未準備。";
  $("dots-next").textContent = phase === "unconfirmed" ? "回収が未確認です。再接続せず音声資源の確認が必要です。" :
    prepared && dotsAudio?.claimable ? "この画面で「準備を引き継ぐ」を押してから、Dotsを手動開始してください。" :
    routed ? `対象音声のみ一時切替。手動確認: ${dotsAudio.manual_confirmed ? "本人が確認" : "まだ"} / adapter: ${dotsAudio.adapter} / Dots接続・聴取: 未検証。` :
    "対象を識別できない場合は停止し、準備を解除してください。音声が届くことや聴取できたことは別の確認です。";
}
const sipInputs = ["sip-registrar", "sip-registrar-port", "sip-user", "sip-password", "sip-client-host", "sip-bind", "sip-media", "sip-identify", "sip-expiration", "sip-client-user", "sip-client-port", "sip-port", "sip-rtp-port", "sip-consent"];
const setupInputs = ["api-key", "api-model", "api-voice", "api-backend", "api-backend-model", "api-elapsed", "api-usage", "api-spec", "api-live-consent", "api-backend-consent", "api-private-proxy", "api-technical-short", "api-source", "api-external-consent", ...sipInputs];
function missingSetup() {
  const missing = [];
  if (!$("api-key").value.trim() && !($("api-use-saved").checked && setupKeyState === "saved")) missing.push("利用キー");
  if (!$("api-model").value.trim()) missing.push("AIモデル");
  if (!$("api-voice").value.trim()) missing.push("音声");
  if (!$("api-backend").value) missing.push("受付backendの選択");
  if ($("api-backend").value === "responses" && !$("api-backend-model").value.trim()) missing.push("Responsesモデル");
  if ($("api-private-proxy").checked && ($("api-backend").value !== "responses" || $("api-backend-model").value.trim() !== "gpt-6-luna")) missing.push("私的指示用のgpt-6-luna");
  if ($("api-technical-short").checked && ($("api-source").value !== "browser-pcm" || !$("api-private-proxy").checked || Number($("api-elapsed").value) !== 120 || Number($("api-usage").value) !== 120)) missing.push("短い試験のブラウザ発信者・私的指示・120秒設定");
  for (const id of ["api-elapsed", "api-usage"]) {
    const value = Number($(id).value);
    if (!Number.isFinite(value) || value <= 0 || value > 420) missing.push(id === "api-elapsed" ? "停止までの経過時間（420秒以内）" : "usage停止時間（420秒以内）");
  }
  if (!$("api-spec").checked) missing.push("公式仕様・価格の確認");
  if (!$("api-live-consent").checked) missing.push("Live利用の確認");
  if ($("api-backend").value === "responses" && !$("api-backend-consent").checked) missing.push("Responses利用の確認");
  if (["external-pcm", "browser-pcm"].includes($("api-source").value) && !$("api-external-consent").checked) missing.push("発信者音声の利用確認");
  if ($("api-source").value === "pjsip") {
    if (["sip-registrar", "sip-client-host", "sip-bind", "sip-media", "sip-identify"].some(id => !$(id).value.trim())) missing.push("HGWの接続先とIPv4");
    if (!/^[A-Za-z0-9_-]{1,64}$/.test($("sip-user").value) || !/^[A-Za-z0-9_-]{1,64}$/.test($("sip-password").value)) missing.push("使用可能なSIP認証情報");
    if (!["sip-registrar-port", "sip-expiration"].every(id => Number.isInteger(Number($(id).value)) && Number($(id).value) > 0)) missing.push("SIP port・登録期限");
    if (!$("sip-consent").checked) missing.push("対象内線への登録・着信試験の許可");
  }
  return missing;
}
function setupRender(status, ok = true) {
  const previousPhase = setupPhase;
  setupPhase = status.phase;
  if (!ok) setupFailure = true;
  else if (status.action && status.action !== "status") setupFailure = false;
  if (typeof status.test_backend === "boolean") setupTestBackend = status.test_backend;
  if (typeof status.key_state === "string") setupKeyState = status.key_state;
  if (status.budget && typeof status.budget === "object") setupBudget = status.budget;
  if (status.external_audio) dotsAudio = status.external_audio;
  if (typeof status.managed_audio === "boolean") setupManaged = status.managed_audio;
  if (Object.hasOwn(status, "pjsip_plan_binding")) setupPjsipBinding = status.pjsip_plan_binding;
  if (status.action?.startsWith("audio-") && status.action !== "status") {
    dotsActionError = ok ? "" : "音声操作を完了できませんでした。対象と接続状態を確認し、必要なら準備を解除してください。";
  }
  if (Array.isArray(status.candidates)) {
    dotsCandidates = status.candidates;
    const select = $("dots-stream");
    select.replaceChildren(new Option(dotsCandidates.length ? "対象を選択" : "識別できるDots音声がありません", ""),
      ...dotsCandidates.map(c => new Option(`${c.application} · ${c.name}${c.binary ? ` · ${c.binary} (PID ${c.pid})` : ""}`, c.serial)));
  }
  if (setupPhase !== "idle") { $("api-mode").value = "live"; $("api-fields").hidden = false; }
  if (["starting", "running", "stopping", "finished"].includes(setupPhase) && ["idle", "prepared"].includes(previousPhase)) $("api-panel").open = false;
  const live = $("api-mode").value === "live", editable = setupPhase === "idle" && !setupBusy;
  $("api-mode").disabled = !editable;
  for (const id of setupInputs) $(id).disabled = !editable;
  const responses = $("api-backend").value === "responses";
  $("api-backend-model").disabled = !editable || !responses;
  $("api-backend-consent").disabled = !editable || !responses;
  $("api-private-proxy").disabled = !editable || !responses;
  $("api-external-consent").disabled = !editable || !["external-pcm", "browser-pcm"].includes($("api-source").value);
  const pjsip = $("api-source").value === "pjsip", pjsipPrepared = setupPhase === "prepared" && !!setupPjsipBinding;
  $("sip-fields").hidden = !pjsip && !pjsipPrepared;
  for (const id of sipInputs) $(id).disabled = !editable || !pjsip;
  $("sip-plan-state").textContent = pjsipPrepared ? `この単回設定の計画ID: ${setupPjsipBinding}。開発側の適用計画と本人の費用再照合が必要です。` : "この内線設定に一致する費用計画が別途必要です。";
  const missing = missingSetup();
  $("api-check").disabled = !live || !editable || !setupToken || missing.length > 0 || (budgetDirty && !setupTestBackend);
  $("api-save-key").disabled = !live || !editable || !setupToken || !$("api-key").value.trim();
  $("api-delete-key").disabled = !live || setupBusy || !setupToken || !["idle", "prepared", "finished"].includes(setupPhase) || setupKeyState !== "saved";
  $("api-use-saved").disabled = !editable || setupKeyState !== "saved";
  if (setupKeyState !== "saved") $("api-use-saved").checked = false;
  $("api-key-state").textContent = {saved: "キーは保存済み（再表示しません）。", not_saved: "キーは保存されていません。", unavailable: "保存先を安全に確認できません。"}[setupKeyState] || "保存状態は不明です。";
  if (setupBudget && Array.isArray(setupBudget.record_references)) renderBudgetRecords(setupBudget.record_references);
  const budgetEditable = (["idle", "finished"].includes(setupPhase) || pjsipPrepared) && !setupBusy;
  for (const id of budgetInputs) $(id).disabled = !budgetEditable || !setupToken;
  $("budget-save").disabled = !live || !budgetEditable || !setupToken;
  const budgetReason = pjsipPrepared && setupBudget?.reason === "settings_mismatch" ? "この固定内線設定に一致する開発側の費用計画と再照合が必要です。" : budgetReasons[setupBudget?.reason];
  $("budget-message").textContent = `${budgetMessage} ${budgetDirty ? "変更は未保存です。内容を再照合してください。" : (budgetReason || "")}`;
  const plan = setupBudget?.reconciliation;
  $("budget-plan").textContent = plan?.input_tokens ? `保存済みの参考計画：1回の入力 ${plan.input_tokens} token・想定 ${plan.calls} 回、遅延 ${plan.delay_seconds} 秒・${plan.delay_calls} 回。根拠：${plan.plan_basis} / ${plan.delay_basis}。現在使えるかは照合結果で確認します。` : "開発側の計画未確認。利用者による推測入力では解除できません。";
  const dollars = value => typeof value === "number" ? `$${value.toFixed(6)}` : "不明";
  const previousExposure = typeof setupBudget?.previous_exposure_live_usd === "number" && typeof setupBudget?.previous_exposure_responses_usd === "number" ? ` / 前回未確定の予約持越し Live ${dollars(setupBudget.previous_exposure_live_usd)}・Responses ${dollars(setupBudget.previous_exposure_responses_usd)}（前回の停止後・sideband余裕を含み、確定額ではない）` : "";
  const riskDetail = setupBudget?.historical_risk ? `過去の仮定付き引当 Live ${dollars(setupBudget.historical_risk_live_usd)}・Responses ${dollars(setupBudget.historical_risk_responses_usd)}（上限の証明ではなく未反映も不明）${previousExposure} / 次回の停止後余裕 ${dollars(setupBudget.stop_margin_usd)} / 計画上の残余 ${dollars(setupBudget.planned_headroom_usd)}（残高ではない）` : `未反映・終了不明の引当 Live ${dollars(setupBudget?.unreflected_live_usd)}・Responses ${dollars(setupBudget?.unreflected_responses_usd)}`;
  const nextLive = setupBudget?.plan_conditions?.private_sideband_reserve_usd ? "次回Live・sideband余裕" : "次回Live";
  $("api-budget").textContent = setupBudget?.reason === "prior_history_required" ? budgetReasons.prior_history_required : !setupBudget || setupBudget.ledger_status === "unavailable" ? "予算記録を確認できません。有料開始停止。" : setupBudget.ledger_status === "pending" ? "試行の費用記録が未完了です。有料開始停止。プロセスと公式費用を確認し、開発者による復旧が必要です。金額入力では解除できません。" : `累積上限 $${setupBudget.limit_usd} / 試行記録 ${setupBudget.attempts} 件 / 転記された公式観測 ${dollars(setupBudget.actual_total_usd)} / ${riskDetail} / ${nextLive} ${dollars(setupBudget.next_live_estimate_usd)}・Responses ${dollars(setupBudget.next_responses_estimate_usd)} / 既存余裕 $${setupBudget.reserve_usd} / ${budgetReason || "費用が不明です。有料開始停止。"}`;
  const dotsReady = !setupManaged || (dotsAudio?.phase === "routed" && dotsAudio?.manual_confirmed);
  $("api-start").disabled = setupPhase !== "prepared" || setupBusy || setupTestBackend || setupBudget?.allowed !== true || budgetDirty || !dotsReady;
  $("api-start").classList.toggle("primary", !setupTestBackend);
  $("api-start-test").classList.toggle("primary", setupTestBackend);
  $("api-start-test").hidden = !setupTestBackend;
  $("api-start-test").disabled = setupPhase !== "prepared" || setupBusy || !setupTestBackend || !dotsReady;
  $("api-capability").textContent = setupTestBackend ? "テスト用設定・実API開始不可。非課金操作で同じrunnerを検査します。" : "実API試験は本人の明示許可が必要です。";
  $("api-cancel").disabled = !["prepared", "starting", "running", "stopping"].includes(setupPhase) || setupBusy;
  $("api-reset").disabled = setupPhase !== "finished" || setupBusy;
  $("api-check-reason").textContent = !setupToken ? "画面との設定接続を確認してください。" : !editable ? "確認中・試験中は設定を変更できません。取消・停止または結果確認のあとに戻れます。" : budgetDirty && !setupTestBackend ? "照合欄に未保存の変更があります。内容を再照合してください。" : missing.length ? `設定を確認する前に必要です：${missing.join("、")}。上の設定欄から補ってください。` : "入力がそろいました。設定の確認だけではAPIに通信しません。";
  $("api-start-reason").textContent = !dotsReady ? "Dotsの対象音声と手動操作が未確認です。設定を取消し、音声接続の準備からやり直してください。" : setupTestBackend ? "ローカルの非課金試験だけ開始できます。実APIには接続できません。" : budgetDirty ? "照合欄の変更は未保存です。内容を再照合してください。" : setupBudget?.reason === "settings_mismatch" ? (pjsipPrepared ? "この固定内線設定に一致する開発側の費用計画と再照合が必要です。" : budgetReasons.settings_mismatch) : setupBudget?.allowed !== true ? `${budgetReasons[setupBudget?.reason] || "現在の利用料金・残予算が未確認のため、有料開始を停止しています。"} キーや設定の再入力だけでは解除されません。非課金のお試しは「3. 試す」から使えます。` : setupPhase !== "prepared" ? "先に「設定を確認（通信なし）」を完了してください。" : "実APIの開始には料金が生じます。この開始ボタンを押すまで接続しません。";
  const text = {idle: live ? "未確認。入力だけでは通信しません。" : "模擬モード。実APIには接続していません。",
    prepared: "形式を確認しました。認証・通信はしていません。開始するまで接続しません。",
    starting: "単回試験を準備中。停止できます。", running: "単回runnerを実行中。通話状態は下の画面を確認してください。",
    stopping: "停止を要求しました。終了・回収の確認を待っています。", finished: "試験終了。終了結果と対象channel・sessionの確認状態を確認してください。"};
  let output = text[setupPhase] || "状態を確認できません。";
  if (!ok) output = "操作を拒否しました。入力・許可・現在の試験状態を確認してください。 " + output;
  if (status.result) {
    const r = status.result;
    output += ` 理由: ${r.reason || "未確認"} / session: ${r.finalization || "未確認"} / 対象channel終話: ${r.channel_end_confirmed ? "確認" : "未確認"} / PBX回収: ${r.owned_pbx_stopped ? "確認" : "未確認"}`;
    output += ` / 接続試行: ${Number.isFinite(r.connection_attempts) ? r.connection_attempts : "未確認"} / 経過: ${Number.isFinite(r.elapsed_seconds) ? `${r.elapsed_seconds}秒` : "未確認"} / usage: ${Number.isFinite(r.usage_seconds) ? `${r.usage_seconds}秒` : "未確認"} / 費用記録: ${r.budget_recorded === true ? "保存" : r.budget_recorded === false ? "未確認" : "対象外"}`;
    if (r.elapsed_limit_exceeded === true) output += " / 時間内の回収は未確認";
    if (r.startup_diagnostic && typeof r.startup_diagnostic === "object") {
      const d = r.startup_diagnostic;
      const stages = {connect_attempt: "接続試行", ws_established: "WS確立", session_start_sent: "session.start送信", session_started: "session.started受信"};
      const failures = {timeout: "時間切れ", dns: "DNS", tls: "TLS", connection_refused: "接続拒否",
        http_rejected: "HTTP拒否", session_rejected: "session開始拒否", thread_start: "開始処理失敗",
        sideband_unavailable: "観測用接続の開始失敗", primary_start_timeout: "session開始の時間切れ",
        sideband_start_timeout: "観測用接続の準備時間切れ", unknown: "不明"};
      const stage = Object.hasOwn(stages, d.stage) ? stages[d.stage] : "未観測";
      const failure = Object.hasOwn(failures, d.failure) ? failures[d.failure] : "未確認";
      output += ` / 到達: ${stage} / 接続診断: ${failure}`;
      if (d.failure === "http_rejected" && Number.isInteger(d.http_status) && d.http_status >= 100 && d.http_status <= 599)
        output += ` / HTTP: ${d.http_status}`;
      if (d.elapsed_seconds && typeof d.elapsed_seconds === "object") {
        const times = Object.keys(stages).filter(key => typeof d.elapsed_seconds[key] === "number" &&
          Number.isFinite(d.elapsed_seconds[key]) && d.elapsed_seconds[key] >= 0 && d.elapsed_seconds[key] <= 86400)
          .map(key => `${stages[key]} ${d.elapsed_seconds[key]}秒`);
        if (times.length) output += ` / 接続試行から: ${times.join("、")}`;
      }
    }
  }
  $("api-status").textContent = output;
  dotsRender();
  renderJourney();
}
function setupSend(action, settings, fields = {}) {
  if (!setupToken || setupSocket?.readyState !== WebSocket.OPEN || (setupBusy && action !== "status")) return false;
  setupBusy = action !== "status";
  try { setupSocket.send(JSON.stringify({action, token: setupToken, ...fields, ...(settings ? {settings} : {})})); }
  finally { if (settings) { settings.key = null; if (settings.sip_profile) settings.sip_profile.password = null; } }
  return true;
}
$("api-mode").onchange = () => { $("api-fields").hidden = $("api-mode").value !== "live"; $("api-key").value = ""; $("sip-password").value = ""; setupRender({phase: setupPhase}); };
$("api-backend").onchange = () => { if ($("api-backend").value !== "responses") { $("api-backend-model").value = ""; $("api-backend-consent").checked = false; $("api-private-proxy").checked = false; } setupRender({phase: setupPhase}); };
$("api-source").onchange = () => { if (!["external-pcm", "browser-pcm"].includes($("api-source").value)) $("api-external-consent").checked = false; if ($("api-source").value !== "pjsip") { $("sip-password").value = ""; $("sip-consent").checked = false; } setupRender({phase: setupPhase}); };
$("api-technical-short").onchange = () => { $("api-elapsed").value = $("api-technical-short").checked ? "120" : "300"; $("api-usage").value = $("api-technical-short").checked ? "120" : "420"; setupRender({phase: setupPhase}); };
for (const id of [...setupInputs, "api-use-saved"]) $(id).addEventListener("input", () => setupRender({phase: setupPhase}));
for (const id of budgetInputs) $(id).addEventListener("input", () => { budgetDirty = true; setupRender({phase: setupPhase}); });
$("api-save-key").onclick = () => {
  const settings = {key: $("api-key").value}; $("api-key").value = "";
  try { if (!setupSend("save-key", settings)) $("api-status").textContent = "設定接続がありません。キーは消去しました。"; }
  catch (_) { $("api-status").textContent = "保存要求を送信できませんでした。キーは消去しました。"; }
  finally { settings.key = null; }
  setupRender({phase: setupPhase});
};
$("api-delete-key").onclick = () => { $("api-key").value = ""; setupSend("delete-key"); setupRender({phase: setupPhase}); };
$("budget-save").onclick = () => {
  const utc = id => { const v = $(id).value; return v ? v + (v.length === 16 ? ":00Z" : "Z") : ""; };
  const settings = {source: $("budget-source").value, organization: $("budget-org").value.trim(), project: $("budget-project").value.trim(),
    period_start: utc("budget-start"), period_end: utc("budget-end"), observed_at: utc("budget-observed"), amount: $("budget-amount").value,
    kind: "aggregate-v1", records: budgetRecords.map(record => record.id),
    coverage_evidence: $("budget-coverage-evidence").value.trim(),
    history_included: $("budget-history-included").checked, account_confirmed: $("budget-account-confirmed").checked};
  budgetSubmittedForm = budgetFormFingerprint();
  try { if (!setupSend("reconcile-budget", settings)) { budgetSubmittedForm = null; budgetMessage = "設定接続がありません。再接続してから照合してください。"; } }
  catch (_) { budgetSubmittedForm = null; budgetMessage = "照合を送信できませんでした。再接続してからやり直してください。"; }
  setupRender({phase: setupPhase});
};
$("api-check").onclick = () => {
  browserCallerSelected = $("api-source").value === "browser-pcm";
  const settings = {key: $("api-key").value, model: $("api-model").value.trim(), voice: $("api-voice").value.trim(),
    backend: $("api-backend").value, backend_model: $("api-backend-model").value.trim(), source: $("api-source").value,
    elapsed: Number($("api-elapsed").value), usage: Number($("api-usage").value),
    spec_reviewed: $("api-spec").checked, live_consent: $("api-live-consent").checked, backend_consent: $("api-backend-consent").checked,
    private_proxy: $("api-private-proxy").checked, technical_short: $("api-technical-short").checked, use_saved_key: $("api-use-saved").checked};
  if (settings.source === "external-pcm") { settings.external_audio_consent = $("api-external-consent").checked; settings.managed_audio = true; }
  if (settings.source === "browser-pcm") { settings.source = "external-pcm"; settings.external_audio_consent = $("api-external-consent").checked; settings.managed_audio = false; settings.browser_audio = true; }
  if (settings.source === "pjsip") {
    settings.sip_profile = {registrar_host: $("sip-registrar").value.trim(), registrar_port: Number($("sip-registrar-port").value),
      username: $("sip-user").value, password: $("sip-password").value, expiration: Number($("sip-expiration").value),
      client_host: $("sip-client-host").value.trim(), bind_address: $("sip-bind").value.trim(),
      media_address: $("sip-media").value.trim(), identify_address: $("sip-identify").value.trim()};
    const optional = [["client_user", "sip-client-user"], ["client_port", "sip-client-port"], ["sip_port", "sip-port"], ["rtp_port", "sip-rtp-port"]];
    for (const [name, id] of optional) if ($(id).value.trim()) settings.sip_profile[name] = name === "client_user" ? $(id).value.trim() : Number($(id).value);
    settings.sip_consent = $("sip-consent").checked;
  }
  $("api-key").value = "";
  $("sip-password").value = "";
  try { if (!setupSend("prepare", settings)) $("api-status").textContent = "設定接続がありません。キーは消去しました。"; }
  catch (_) { $("api-status").textContent = "設定を送信できませんでした。キーは消去しました。"; }
  finally { settings.key = null; if (settings.sip_profile) settings.sip_profile.password = null; }
  setupRender({phase: setupPhase});
};
$("api-start").onclick = () => { releaseAudio(); setupSend("start"); setupRender({phase: setupPhase}); };
$("api-start-test").onclick = () => { releaseAudio(); setupSend("start-test"); setupRender({phase: setupPhase}); };
$("api-cancel").onclick = () => { $("api-key").value = ""; $("sip-password").value = ""; setupSend("cancel"); setupRender({phase: setupPhase}); };
$("api-reset").onclick = () => { setupSend("reset"); setupRender({phase: setupPhase}); };
$("dots-prepare").onclick = () => { setupSend("audio-prepare"); dotsRender(); };
$("dots-release").onclick = () => { setupSend("audio-release"); dotsRender(); };
$("dots-scan").onclick = () => { setupSend("audio-scan"); dotsRender(); };
$("dots-stream").onchange = $("dots-isolated").onchange = $("dots-manual").onchange = dotsRender;
$("dots-route").onclick = () => { setupSend("audio-route", {serial: $("dots-stream").value, isolated: $("dots-isolated").checked}); dotsRender(); };
$("dots-confirm").onclick = () => { setupSend("audio-confirm", {manual_steps: $("dots-manual").checked}); dotsRender(); };
$("dots-ai").onclick = () => {
  $("api-panel").open = true; $("api-technical").open = true;
  $("api-mode").value = "live"; $("api-fields").hidden = false;
  $("api-source").value = "external-pcm"; $("api-external-consent").checked = true;
  setupRender({phase: setupPhase}); $("api-panel").scrollIntoView();
};
$("clear-transcript").onclick = () => {
  if (!lastStatus?.transcript || !lastStatus?.binding) return;
  const binding = {call_record_id: lastStatus.transcript.call_record_id, connection_generation: lastStatus.transcript.connection_generation};
  clearRequest = {identity: `${binding.call_record_id}/${binding.connection_generation}`, revision: lastStatus.transcript.revision};
  if (!setupSend("clear-transcript", null, {binding})) { clearRequest = null; message("消去接続がありません。再接続してからお試しください。"); }
  renderConversation(lastStatus);
};
setupSocket = new WebSocket(`ws://${location.host}/setup`);
setupSocket.onmessage = ({data}) => {
  const event = JSON.parse(data);
  if (event.type === "ready") setupToken = event.token;
  setupBusy = false;
  if (event.action === "reconcile-budget") {
    budgetDirty = !event.ok || budgetSubmittedForm !== budgetFormFingerprint(); budgetSubmittedForm = null;
    budgetMessage = event.ok ? "集計観測の照合を保存しました。提供元の検証ではありません。" : "照合できませんでした。組織・project、UTC期間、包含の根拠と反映・終了状態を見直し、確認できなければ開発側に相談してください。有料開始は停止中です。";
  }
  if (event.action === "clear-transcript" && clearRequest) {
    if (event.ok && clearRequest.identity === transcriptIdentity) {
      transcriptMinimumRevision = Math.max(transcriptMinimumRevision, clearRequest.revision + 1);
      $("conversation-list").replaceChildren(); $("conversation-empty").hidden = false;
      message("会話文字の保持分を消去しました。受付項目は残ります。");
    } else if (!event.ok) message("会話文字の消去を確認できませんでした。通話と接続を確認してください。");
    clearRequest = null;
  }
  setupRender(event, event.ok !== false);
  if (lastStatus) renderConversation(lastStatus);
};
setupSocket.onclose = () => { setupToken = null; setupBusy = false; $("api-key").value = ""; $("sip-password").value = ""; releaseCaller(); setupRender({phase: setupPhase}); $("api-status").textContent = "設定接続が切断されました。準備中のキーは破棄されます。実行中なら再読込して終了を確認してください。"; };
setInterval(() => { if (!setupBusy) setupSend("status"); }, 1000);
control = new WebSocket(`ws://${location.host}/control`);
control.onopen = () => { connected = true; $("connection").textContent = "Python console 接続済み"; };
control.onmessage = ({data}) => {
  const event = JSON.parse(data);
  if (event.type === "status") render(event);
  if (event.type === "result") {
    pending = false;
    if (!event.ok) error(event.error);
    else {
      const binding = lastStatus?.binding, actionBinding = pendingAction?.binding;
      if (["proxy-send", "proxy-stage", "proxy-cancel"].includes(pendingAction?.action) && actionBinding &&
          binding?.call_record_id === actionBinding.call_record_id && binding?.connection_generation === actionBinding.connection_generation &&
          binding?.owner === actionBinding.owner && $("private-proxy-input").value === pendingAction.text) $("private-proxy-input").value = "";
      message("操作を受け付けました。実際の発話や聴取とは別に状態を確認できます。");
    }
    pendingAction = null; render(lastStatus);
  }
};
control.onclose = () => {
  connected = false; pending = false; $("connection").textContent = "画面接続切断";
  ++serverHistoryRequest; serverReceptionRecords = []; serverHistoryState = "接続切断・読出し未確認";
  render(lastStatus); updateReceptionHistory(); releaseAudio(); releaseCaller();
};
window.addEventListener("pagehide", () => { $("api-key").value = ""; $("sip-password").value = ""; $("private-proxy-input").value = ""; setupSocket.close(); releaseAudio(); releaseListen(); control.close(); });
