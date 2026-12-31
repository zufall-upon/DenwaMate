"use strict";
const $ = id => document.getElementById(id);
let control, audio, context, worklet, stream, source, connected = false, pending = false, lastStatus;
let actionSerial = 0;
let audioMode = null, audioSerial = 0, audioReleased = false;
let listenAudio, listenContext, listenNode, listenSerial = 0;
let callerAudio, callerContext, callerNode, callerStream, callerSource, callerSerial = 0, callerBinding, callerFixedClosing;
const personalBrowserFragment = typeof location.hash === "string" && /^#personal-browser=([A-Za-z0-9_-]{43})$/.exec(location.hash);
let personalBrowserCapability = personalBrowserFragment ? personalBrowserFragment[1] : null;
let personalBrowserAuthorized = false;
if (personalBrowserCapability) window.history.replaceState(null, "", location.pathname + location.search);
let browserCallerSelected = false;
let beginnerAutoStart = false, beginnerCancelRequested = false, beginnerCancelled = false, beginnerError = "";
let resultCopyIdentity = null, resultReviewIdentity = null, endCheckIdentity = null;
let resultTranscriptUncertain = true;
let setupOwnsPreparation = false;
let wizard = null, wizardForced = false; // This visit's setup input; saved keys and history live on the server.
const callerStats = {inputFrames: 0, outputFrames: 0, playedFrames: 0};
let transcriptIdentity = null, transcriptMinimumRevision = 0, clearRequest = null;
let proxyIdentity = null, proxySeenAvailable = false, proxySelectedForCall = false;
let proxySelectedAuthoritative = null, pendingProxySelection = false, pendingAction = null;
let stagedProxy = null;
// The first instruction sent from this browser asks once to confirm its charge.
const proxyCostKey = "denwamate.proxyCostConfirmed";
let proxyCostConfirming = false;
function proxyCostConfirmed() {
  try { return localStorage.getItem(proxyCostKey) === "1"; } catch { return false; }
}
const observedCallBindings = new Map();
let latestBoundCall = null;
const stats = {inputFrames: 0, outputFrames: 0, playedFrames: 0, resets: 0, errors: [], playedSourceFeatures: [], postGainPeak: 0};
const listenStats = {frames: 0, played: 0, sourceFeatures: []};
window.denwamateDiagnostics = () => ({...stats, listen: {...listenStats, audioState: listenContext?.state || "closed"}, caller: {...callerStats, audioState: callerContext?.state || "closed", tracks: callerStream?.getTracks().filter(track => track.readyState === "live").length || 0}, audioState: context?.state || "closed", status: lastStatus});
const stateNames = {idle: "待機", starting: "模擬着信を準備中", "waiting-incoming": "着信待ち", greeting: "応答・先行挨拶", "mock-ai": "模擬AI応対", preparing: "交代準備中", human: "模擬人間応対", ending: "終話処理中", ended: "終話", fault: "媒体障害で終了", "handoff-failed": "交代未成立・AI停止中"};
function message(text, detail = "") {
  $("action-message").textContent = text;
  $("action-detail").hidden = !detail;
  $("action-detail-text").textContent = detail;
}
function error(error) {
  const raw = String(error?.message || error);
  stats.errors.push(String(error)); stats.errors = stats.errors.slice(-10);
  if (/[ぁ-んァ-ヶ一-龠]/.test(raw)) message(raw);
  else message("操作できませんでした。画面の状態を確認して、もう一度お試しください。", String(error));
}
const receptionHistoryKey = "denwamate.reception-history.v1";
let serverReceptionRecords = [], serverHistoryState = "履歴を読み込み中です。", serverHistoryRequest = 0, historyRefreshKey = "";
let historyReadKey = null, historyReadSerial = 0;
let historyBusy = false, historyNeedsRefresh = false, historyNotice = "";
let historyRenderKey = "";
const historyDrafts = new Map(), handlingNames = {unhandled: "未対応", in_progress: "対応中", done: "対応済み"};
function handlingOf(record) { return record.handling || {status: "unhandled", revision: 0}; }
function coverageObservationTime(value) {
  // Coverage is written as UTC ISO by the archive; don't guess older formats
  // or normalize invalid dates into an apparently valid observation.
  if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|\+00:00)$/.test(value) || value.startsWith("0000-")) return "確認できません";
  const instant = new Date(value);
  if (!Number.isFinite(instant.getTime()) || instant.toISOString().slice(0, 19) !== value.slice(0, 19)) return "確認できません";
  return `${new Intl.DateTimeFormat("ja-JP", {timeZone: "Asia/Tokyo", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23"}).format(instant)}（日本時間・JST）`;
}
function transcriptCoverageText(coverage) {
  const gap = coverage?.human_gap;
  if (gap?.boundary === "handoff-attempt") {
    const route = gap.route === "confirmed" ? "有人区間の会話文字は未取得です。" :
      "切替の成立は未確認です。有人区間があれば、その会話文字は未取得です。";
    const end = gap.ended_at === null ? " / 終話処理前" : ` / 終話処理の観測 ${coverageObservationTime(gap.ended_at)}`;
    const complete = coverage.completeness === "incomplete" ? "通話全体の会話文字は不完全です。" : "通話全体の会話文字が完全かは未確認です。";
    return `${complete}${route}（切替要求の観測 ${coverageObservationTime(gap.started_at)}${end}。実際の切替・終話時刻とは限りません。）`;
  }
  return "通話全体の会話文字が完全かは未確認です。有人交代した場合、その後の会話文字は未取得です。";
}
const receptionRejectionNames = {
  revision: "受付状態の版が一致しない", evidence_missing: "根拠の文字を確認できない",
  evidence_ambiguous: "根拠が複数に一致", evidence_rejected: "根拠を受け付けられない",
  confirmation_evidence: "確認の根拠が不足", retired: "AI区間の終了",
  invalid_arguments: "候補の形式", unknown_function: "関数の種類", capacity: "処理上限",
  ambiguous_delegation: "処理対象が曖昧", not_connected: "受付への接続なし", other: "その他・詳細不明"
};
const receptionPendingNames = {evidence_wait: "発信者の根拠文字を照合できず待機",
  caller_settling: "発信者の返答の終了を待機", audio_wait: "音声出力の確認を待機", other: "その他・詳細不明"};
function receptionProcessingText(observation) {
  const counts = observation?.counts, reasons = observation?.rejections;
  const keys = ["pending_created", "proposal_rejected", "proposal_applied"];
  const valid = number => Number.isSafeInteger(number) && number >= 0 && number <= 65535;
  if (observation?.availability !== "observed" || !counts || !reasons ||
      !keys.every(key => valid(counts[key])) || typeof observation.saturated !== "boolean")
    return "受付候補の処理理由は記録されていないか、この画面では未確認です。";
  const details = Object.entries(receptionRejectionNames).flatMap(([key, label]) =>
    valid(reasons[key]) && reasons[key] > 0 ? [`${label} ${reasons[key]}件`] : []);
  const reason = counts.proposal_rejected > 0 ?
    (details.length ? ` 拒否の分類: ${details.join("、")}。` : " 拒否の理由は未確認です。") : "";
  const pendingDetails = Object.entries(receptionPendingNames).flatMap(([key, label]) =>
    valid(observation.pending_reasons?.[key]) && observation.pending_reasons[key] > 0 ?
      [`${label} ${observation.pending_reasons[key]}件`] : []);
  const pending = counts.pending_created > 0 ?
    (pendingDetails.length ? ` 保留時の分類: ${pendingDetails.join("、")}。` :
      " 保留の理由は記録されていないか未確認です。") : "";
  const saturated = observation.saturated ? " 件数の一部は上限に達しており、実数は不明です。" : "";
  return `受付更新の途中で観測: 保留 ${counts.pending_created}件、拒否 ${counts.proposal_rejected}件、適用 ${counts.proposal_applied}件。途中の累計で、現在の各項目の状態や保存成功とは別です。${pending}${reason}${saturated}`;
}
function receptionFieldLabel(label, provenance) {
  if (typeof label !== "string") return "未取得";
  if (label.startsWith("確認済み:")) {
    if (provenance?.origin === "ai") {
      const quote = provenance.quote_alignment === "matched" ? "会話文字と一致" : "会話文字との一致は未確認";
      return `相手が確認済み（AI候補・${quote}）: ${label.slice("確認済み:".length).trimStart()}`;
    }
    return label.replace("確認済み:", "相手が確認済み:");
  }
  if (label.startsWith("確認待ち:") && provenance?.origin === "ai") {
    const quote = provenance.quote_alignment === "matched" ? "会話文字と一致" : "会話文字との一致は未確認";
    return `AI候補・相手未確認（${quote}）: ${label.slice("確認待ち:".length).trimStart()}`;
  }
  return label;
}
// Keep provenance in the saved record while presenting the confirmation
// distinction, rather than its implementation details, in the work area.
function customerFieldLabel(label, provenance) {
  if (typeof label !== "string") return "未取得";
  if (label.startsWith("確認済み:")) return label.replace("確認済み:", "相手が確認済み:");
  if (label.startsWith("確認待ち:"))
    return label.replace("確認待ち:", provenance?.origin === "ai" ? "AI候補・未確認:" : "確認待ち:");
  return label;
}
function receptionReviewGuidance(fields, provenance = {}) {
  const correction = "対応状況の変更では受付内容を訂正できません。";
  if (!fields || ["name", "purpose", "callback"].some(key => !fields[key] ||
      !["missing", "pending", "confirmed", "refused"].includes(fields[key].state)))
    return `受付内容は未確認です。会話文字を確認してください。${correction}`;
  if (["name", "purpose", "callback"].some(key => fields[key].state === "pending" && provenance[key]?.origin === "ai"))
    return `AI候補は相手に確認されていません。会話文字を確認してください。${correction}`;
  if (["name", "purpose", "callback"].some(key => ["missing", "pending"].includes(fields[key].state)))
    return `未取得または確認待ちの項目があります。会話文字を確認してください。${correction}`;
  return `受付内容を確認してください。${correction}`;
}
// What became of the call after the phone reception stopped with an error.
// [short label for the history list, sentence]. The call is never hung up for
// an error; "ended", "failed" and "unconfirmed" only describe earlier records.
function phoneHangupText(result) {
  const texts = {
    "left-connected": ["AIエラー・通話はつながったまま", "通話がつながったままです。AI受付がエラーで止まりましたが、本人の通話を切らないよう、DenwaMateは電話を切りません。スマホで通話に出るか、切ってください。"],
    "state-unknown": ["AIエラー・通話状態は未確認", "通話がつながったままの可能性があります。AI受付がエラーで止まり、通話の状態を確認できません。DenwaMateは電話を切りません。スマホで確認してください。"],
    "ended": ["AIエラー・電話を切断", "AI受付がエラーで止まったため、この受付の電話を切りました。"],
    "already-ended": ["AIエラー・先に通話終了", "AI受付がエラーで止まりました。電話は先に切れていました（切る操作はしていません）。"],
    "taken-over": ["AIエラー・本人側のため切らず", "AI受付がエラーで止まりました。通話が本人側（スマホ・保留など）へ移っていたため、電話は切っていません。"],
    "other-call": ["AIエラー・別の通話ありで切らず", "AI受付がエラーで止まりました。別の通話があるため、電話は切っていません。スマホで通話の状態を確認してください。"],
    "failed": ["AIエラー・切断失敗", "AI受付がエラーで止まり、電話を切ろうとしましたが失敗しました。通話が続いている可能性があります。スマホで確認して切ってください。"],
    "unconfirmed": ["AIエラー・切断未確認", "AI受付がエラーで止まり、電話を切る要求を出しましたが、結果を確認できません。スマホで通話の状態を確認してください。"],
  };
  return Object.hasOwn(texts, result) ? texts[result] : null;
}
// Where the caller's voice went on this PC (counts only, no audio): the phone
// worker's Bluetooth capture and frames to WSL, then the WSL reader to reception.
function phoneAudioText(audio) {
  if (!audio || typeof audio !== "object") return "";
  const n = value => Number.isInteger(value) && value >= 0;
  const w = audio.worker && typeof audio.worker === "object" && Object.values(audio.worker).every(n) ? audio.worker : null;
  const s = audio.wsl && typeof audio.wsl === "object" && Object.values(audio.wsl).every(n) ? audio.wsl : null;
  const o = audio.output && typeof audio.output === "object" && Object.values(audio.output).every(n) ? audio.output : null;
  if (!w && !s) return "";
  const pct = (part, whole) => whole > 0 ? Math.round(100 * Math.max(0, part) / whole) + "%" : "不明";
  const lines = ["相手の声の受け取り（このPC内・20msフレーム）"], lost = [];
  // The person cannot hear the far side: how much of the AI's voice the worker
  // played to the phone, of the frames it took while the phone audio ran
  // (played or dropped as late). Quiet frames skipped to shorten the delay and
  // frames that came after the phone audio stopped are listed, not counted.
  let ai = "";
  if (w) {
    const seconds = frames => (frames * 0.02).toFixed(1), taken = w.output_played + w.output_expired;
    ai = `AIの声：再生 ${seconds(w.output_played)}秒／破棄 ${seconds(w.output_expired)}秒（相手に届いた割合 ${pct(w.output_played, taken)}）`;
    if (taken > 0 && w.output_played < 0.8 * taken) ai += "\n※AIの声の多くが相手に届いていない可能性があります。";
    else if (taken > 0 && w.output_played < 0.95 * taken) ai += "\n※AIの声の一部が相手に届いていない可能性があります。";
    const trimmed = n(w.output_trimmed) ? w.output_trimmed : 0;
    if (o) {
      const known = w.output_played + w.output_expired + trimmed + o.stale + o.dropped;
      const after = n(w.output_left) ? w.output_left : Math.max(0, o.received - known);
      const rest = o.received - known - after;
      ai += `\nAIの声の数え合わせ：受付から ${o.received} ＝ 再生 ${w.output_played}・遅れて破棄 ${w.output_expired}` +
        (n(w.output_trimmed) ? `・遅れを縮めるため詰めた無音 ${trimmed}` : "") +
        `・WSLで破棄 ${o.stale + o.dropped}・通話の音声が止まった後に届いた分 ${after}` + (rest ? `・その他 ${rest}` : "");
    }
  }
  if (w) {
    const heard = w.samples / 16000, streamed = w.stream_ms / 1000, made = Math.floor(w.samples / 320);
    lines.push(`Bluetoothから受信：${heard.toFixed(1)}秒分（音声処理 ${streamed.toFixed(1)}秒のうち）・受信の間隔 最大${w.read_gap_max_ms}ms（60ms以上空いた ${w.read_late}回）`);
    lines.push(`通話workerからWSLへ：送信 ${w.frames_sent}・送れず ${w.frames_refused}（作成 ${made}）・worker内の最大の遅れ ${w.frame_age_max_ms}ms`);
    if (o) lines.push(`AIの声（受付→WSL）：受付から ${o.received}・通話workerへ送信 ${o.sent}・WSLで遅れて破棄 ${o.stale}・送れず ${o.dropped}`);
    lines.push(`AIの声（通話worker）：再生 ${w.output_played}・遅れて破棄 ${w.output_expired}` +
      (n(w.output_trimmed) ? `・詰めた無音 ${w.output_trimmed}・再生した声の最大の遅れ ${w.output_age_max_ms}ms` : ""));
    if (streamed > 0) lost.push("Bluetooth→通話worker " + pct(streamed - heard, streamed));
    if (made > 0) lost.push("通話worker " + pct(made - w.frames_sent, made));
    if (s && w.frames_sent > 0) lost.push("通話worker→WSL " + pct(w.frames_sent - s.received, w.frames_sent));
  }
  if (s) {
    lines.push(`WSLで受信：${s.received}・受付へ転送 ${s.sent}・遅れて破棄 ${s.stale}・時刻不整合 ${s.future + s.early}・重複 ${s.repeat}`);
    lines.push(`WSL到着時の遅れ：最大${s.age_max_ms}ms（100ms以上 ${s.aged_100ms}）・WSLの読み取りの空き 最大${s.loop_gap_max_ms}ms`);
    if (s.received > 0) lost.push("WSL→受付 " + pct(s.received - s.sent, s.received));
  }
  if (lost.length) lines.splice(1, 0, "抜けた割合の目安：" + lost.join("・"));
  if (ai) lines.splice(1, 0, ai);
  return lines.join("\n");
}
// Errors from the AI connection (OpenAI Live): the one that stopped the
// reception, and those the call went on after. Type, code and a redacted
// ASCII message only, as recorded in media_diagnostic.
function liveErrorText(diagnostic) {
  if (!diagnostic || typeof diagnostic !== "object") return "";
  const describe = e => [e.type ? "種類 " + e.type : "", e.code ? "コード " + e.code : "", e.message ? "内容 " + e.message : ""]
    .filter(Boolean).join("・") || "種類・コードの記録なし";
  const kinds = {server_error: "AI接続のエラー", backend_response_failed: "受付整理の処理が失敗",
    backend_response_incomplete: "受付整理の処理が途中で終了", backend_error: "受付整理のエラー",
    backend_call_untracked: "受付整理の呼び出しを対応付けられず", backend_call_capacity: "受付整理の呼び出しが上限超過",
    unexpected_session_started: "想定外の開始通知", unknown: "処理できなかった通知"};
  const answered = command => command && command !== "unknown" ? command + " への応答" : "こちらの送信への応答ではない";
  const lines = [], live = diagnostic.first_error?.live_receive;
  const recovery = diagnostic.live_recovery;
  const causes = {"live-receive": "受信できなくなった", "live-closed-active": "AI側のセッションが終了した", "live-input-send": "音声を送れなくなった"};
  if (recovery && typeof recovery === "object") lines.push(recovery.result === "reconnected" ?
    "AIとの接続が使えなくなったため（" + (causes[recovery.cause] || "原因不明") + "）、自動で接続し直して応対を続けました。" :
    "AIとの接続が使えなくなり（" + (causes[recovery.cause] || "原因不明") + "）、自動の接続し直しにも失敗しました。");
  if (live && live.branch === "server_error") lines.push("受付を止めたAI接続のエラー（" + answered(live.client_command) + "）：" +
    (live.server_error ? describe(live.server_error) : "分類 " + live.server_code + "（種類・内容は記録されていません）"));
  for (const e of Array.isArray(diagnostic.live_errors) ? diagnostic.live_errors : [])
    if (e && typeof e === "object") lines.push("通話を続けたAI接続のエラー（" + (e.branch ? (kinds[e.branch] || e.branch) + "・" : "") +
      answered(e.client_command) + "）：" + describe(e));
  return lines.join("\n");
}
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
  const openEntries = new Set([...( $("history-list").querySelectorAll?.("li[data-call-id] > details[open]") || [])]
    .map(details => details.parentElement.dataset.callId));
  const ids = new Set(serverReceptionRecords.map(r => r.call_record_id));
  const stored = serverReceptionRecords.slice().reverse().map(record => {
    const li = document.createElement("li"), time = document.createElement("strong"), text = document.createElement("p");
    const end = record.end_reason === "reception-active" && record.end_status === "unconfirmed" ?
      "受付中・通話終了は未確認" : ({ended: "通話の終了を記録", fault: "異常終了", unconfirmed: "通話終了は未確認"}[record.end_status] || "通話終了は未確認");
    const label = (item, field) => !item ? "未確認" : item.state === "missing" ? "未取得" : item.state === "refused" ? "辞退" :
      customerFieldLabel(`${item.state === "confirmed" ? "確認済み" : "確認待ち"}: ${item.value}`, record.candidate_provenance?.[field]);
    const entry = document.createElement("details"), heading = document.createElement("summary");
    const handling = handlingOf(record);
    const hangup = record.phone_hangup ? phoneHangupText(record.phone_hangup) : null;
    heading.className = "history-summary";
    const fieldSummary = (item, field) => {
      const full = label(item, field);
      if (!item || !["confirmed", "pending"].includes(item.state) || typeof item.value !== "string")
        return [full, ""];
      const suffix = `: ${item.value}`;
      const evidence = record.confirmations?.[field];
      const hasEvidence = evidence && typeof evidence === "object" &&
        ((typeof evidence.question === "string" && evidence.question) ||
         (typeof evidence.answer === "string" && evidence.answer) ||
         (evidence.output_first != null && evidence.output_last != null) ||
         evidence.output_state === "llm-semantic");
      const warning = item.state === "confirmed" && !hasEvidence ? "・確認根拠の保存なし" : "";
      return full.endsWith(suffix) ? [item.value, full.slice(0, -suffix.length) + warning] : [full, warning];
    };
    for (const [caption, value, state] of [
      ["日時", coverageObservationTime(record.observed_at), hangup ? hangup[0] : ""],
      ["氏名", ...fieldSummary(record.fields?.name, "name")],
      ["用件", ...fieldSummary(record.fields?.purpose, "purpose")],
      ["対応状況", handlingNames[handling.status], ""],
    ]) {
      const column = document.createElement("span"), key = document.createElement("small"), content = document.createElement("strong");
      const badge = document.createElement("small");
      key.textContent = caption; content.textContent = value; badge.textContent = state;
      badge.className = "history-field-state"; column.append(key, content, badge); heading.append(column);
    }
    entry.open = openEntries.has(record.call_record_id);
    time.textContent = end;
    text.textContent = `折り返し先: ${label(record.fields?.callback, "callback")}`;
    const guidance = document.createElement("p");
    guidance.className = "history-reception-guidance";
    guidance.textContent = receptionReviewGuidance(record.fields, record.candidate_provenance || {});
    const provenance = document.createElement("details"), provenanceTitle = document.createElement("summary"), provenanceText = document.createElement("p");
    provenanceTitle.textContent = "受付項目の確認状態の詳細";
    provenanceText.textContent = ["name", "purpose", "callback"].map(field => {
      const item = record.fields?.[field];
      const detail = item && ["confirmed", "pending"].includes(item.state) ?
        receptionFieldLabel(`${item.state === "confirmed" ? "確認済み" : "確認待ち"}: ${item.value ?? ""}`, record.candidate_provenance?.[field]) :
        label(item, field);
      return `${({name: "氏名", purpose: "用件", callback: "折り返し先"})[field]}: ${detail}`;
    }).join(" / ");
    provenance.append(provenanceTitle, provenanceText);
    li.dataset.callId = record.call_record_id;
    const labelControl = document.createElement("label"), select = document.createElement("select"), save = document.createElement("button");
    labelControl.textContent = historyNeedsRefresh ? `人の対応状況（前回読込: ${handlingNames[handling.status]}・最新未確認）` :
      `人の対応状況（保存済み: ${handlingNames[handling.status]}）`;
    select.setAttribute("aria-label", `通話 ${record.call_record_id} の人の対応状況`);
    for (const [value, name] of Object.entries(handlingNames)) {
      const option = document.createElement("option"); option.value = value; option.textContent = name; select.append(option);
    }
    select.value = historyDrafts.get(record.call_record_id) || handling.status;
    select.disabled = historyBusy || historyNeedsRefresh;
    save.type = "button"; save.className = "history-handling-save"; save.textContent = "対応状況を保存";
    save.disabled = historyBusy || historyNeedsRefresh || select.value === handling.status;
    select.addEventListener("change", () => {
      historyDrafts.set(record.call_record_id, select.value);
      save.disabled = historyBusy || historyNeedsRefresh || select.value === handling.status;
    });
    save.addEventListener("click", () => setReceptionHandling(record, select.value));
    const show = document.createElement("button"), transcript = document.createElement("div");
    show.type = "button"; show.className = "history-transcript-button"; show.textContent = "会話文字を開く";
    transcript.className = "history-transcript-container"; transcript.hidden = true;
    show.addEventListener("click", async () => {
      if (!transcript.hidden) {
        transcript.hidden = true; show.textContent = "会話文字を開く"; return;
      }
      transcript.hidden = false; show.textContent = "会話文字を閉じる";
      show.disabled = true; transcript.textContent = "会話文字を読み込み中です。";
      try {
        const response = await fetch(`/reception-transcript/${encodeURIComponent(record.call_record_id)}`, {cache: "no-store"});
        if (!response.ok) throw new Error("unavailable");
        const data = await response.json();
        if (data.call_record_id !== record.call_record_id || !Array.isArray(data.fragments)) throw new Error("identity");
        if (data.status === "unavailable") { transcript.textContent = "この通話の全文記録はありません（旧履歴を含む）。"; return; }
        const note = document.createElement("p"), pre = document.createElement("pre"), turns = [];
        note.textContent = `${data.status === "saved" ? "AI区間で受信した会話文字は保存済み" : "AI区間の会話文字は保存未完了・欠落の可能性あり"}。${transcriptCoverageText(data.coverage)} 相手は音声認識の文字、AIは生成文字です。実際の発声や受聴を証明しません。`;
        for (const part of data.fragments) {
          if (!part || !["caller", "assistant"].includes(part.speaker) || typeof part.text !== "string") throw new Error("fragment");
          let turn = turns[turns.length - 1];
          if (!turn || turn.speaker !== part.speaker || turn.segment !== part.ai_segment_id ||
              turn.late !== part.received_after_gate || part.start_ms - turn.end > 1800) {
            turn = {speaker: part.speaker, segment: part.ai_segment_id, late: part.received_after_gate,
              start: part.start_ms, end: part.end_ms, text: ""}; turns.push(turn);
          }
          // Hidden proxy-period deltas share one marker per turn.
          if (!(part.text === HIDDEN_PROXY_TEXT && turn.text.endsWith(HIDDEN_PROXY_TEXT))) turn.text += part.text;
          turn.end = Math.max(turn.end, part.end_ms);
        }
        if (data.fragments.some(part => part.text === HIDDEN_PROXY_TEXT)) {
          note.textContent += " 代弁の文字は、審査した発言案と一致し、対応する音声区間をこの端末から送出できた分だけ表示します。";
        }
        const clock = ms => Number.isFinite(ms) ? `${Math.floor(ms / 60000)}:${(ms % 60000 / 1000).toFixed(1).padStart(4, "0")}` : "時刻未取得";
        pre.className = "history-transcript";
        pre.textContent = turns.map(turn => `[${clock(turn.start)}–${clock(turn.end)}] ${turn.speaker === "caller" ? "相手（音声認識）" : "AI（生成文字）"}${turn.late ? "（停止・交代後の遅着）" : ""}\n${turn.text}`).join("\n\n") || "会話文字は記録されていません。";
        transcript.replaceChildren(note, pre);
      } catch (_) { transcript.textContent = "会話文字の読出しは未確認です。"; }
      finally { show.disabled = false; }
    });
    const evidenceDetails = document.createElement("details"), evidenceTitle = document.createElement("summary"), evidenceText = document.createElement("pre");
    const labels = {name: "氏名", purpose: "用件", callback: "折り返し先"};
    const evidenceLines = Object.entries(record.confirmations || {}).filter(([field, evidence]) =>
      ["name", "purpose", "callback"].includes(field) && evidence && typeof evidence === "object" &&
      ((typeof evidence.question === "string" && evidence.question) ||
       (typeof evidence.answer === "string" && evidence.answer) ||
       (evidence.output_first != null && evidence.output_last != null) ||
       evidence.output_state === "llm-semantic")).map(([field, evidence]) => {
      const semantic = evidence.output_state === "llm-semantic";
      const questionLabel = semantic && !evidence.question_spans?.length ? "AIの確認内容（AIの解釈）" : "AIの確認文（生成文字）";
      const lines = [labels[field] || field], item = record.fields?.[field];
      if (item?.state === "confirmed" && typeof item.value === "string" && item.value &&
          Number.isSafeInteger(item.revision) && item.revision >= 0 &&
          Number.isSafeInteger(evidence.revision) && item.revision === evidence.revision)
        lines.push(`確認対象の値: ${item.value}`);
      if (typeof evidence.question === "string" && evidence.question)
        lines.push(`${questionLabel}: ${evidence.question}`);
      if (typeof evidence.answer === "string" && evidence.answer)
        lines.push(`相手の返答（音声認識）: ${evidence.answer}`);
      if (semantic) lines.push("確認方法: AIによる意味の判断");
      else if (evidence.output_first != null && evidence.output_last != null)
        lines.push(`音声の送出区間: ${evidence.output_first}–${evidence.output_last}`);
      return lines.join("\n");
    });
    evidenceText.className = "history-confirmation";
    evidenceTitle.textContent = "確認の根拠";
    evidenceText.textContent = `${evidenceLines.join("\n\n")}\n\n生成文字は音声送出の証明ではなく、送出の観測も相手の聴取を証明しません。`;
    evidenceDetails.append(evidenceTitle, evidenceText);
    labelControl.append(select); entry.append(heading, time, text, guidance, labelControl, save, show, transcript, provenance);
    if (hangup) {
      const note = document.createElement("p");
      note.className = "history-phone-hangup"; note.textContent = hangup[1];
      entry.append(note);
    }
    const errorText = liveErrorText(record.media_diagnostic);
    if (errorText) {
      const errors = document.createElement("p");
      errors.className = "history-live-errors small"; errors.textContent = errorText;
      entry.append(errors);
    }
    const audioText = phoneAudioText(record.phone_audio);
    if (audioText) {
      const audio = document.createElement("details"), audioTitle = document.createElement("summary"), audioBody = document.createElement("p");
      audio.className = "history-phone-audio"; audioTitle.textContent = "相手の声の受け取り（PC内の記録）";
      audioBody.className = "small"; audioBody.textContent = audioText;
      audio.append(audioTitle, audioBody); entry.append(audio);
    }
    if (evidenceLines.length) entry.append(evidenceDetails);
    li.append(entry); return li;
  });
  const legacy = records.filter(r => !ids.has(r.id)).slice().reverse().map(record => {
    const li = document.createElement("li"), entry = document.createElement("details"), heading = document.createElement("summary"), time = document.createElement("strong"), text = document.createElement("p");
    const formatted = coverageObservationTime(record.observedAt);
    const shownTime = formatted === "確認できません" ? record.observedAt : formatted;
    heading.textContent = `${shownTime} / 以前の記録（旧形式・このブラウザのみ）`;
    time.textContent = `このブラウザで保存: ${shownTime}`;
    text.textContent = `${record.summary} この旧表示では項目ごとの確認根拠を確認できません。`;
    entry.append(heading, time, text); li.append(entry); return li;
  });
  $("history-list").replaceChildren(...stored, ...legacy);
  const observedHistoryState = historyNeedsRefresh ?
    (stored.length ? "最新の履歴を読み込めませんでした。前回読み込んだ履歴を表示中です。再読み込みしてください。" :
      "最新の履歴を読み込めませんでした。前回読み込んだ受付履歴は表示されていません。再読み込みしてください。") : serverHistoryState;
  const historyState = legacy.length ?
    observedHistoryState.replace("受付履歴はまだありません。", "現在の受付履歴は0件です。") : observedHistoryState;
  $("history-status").dataset.stale = String(historyNeedsRefresh);
  $("history-status").textContent = historyState +
    (legacy.length ? ` 以前の記録（このブラウザのみ）: ${legacy.length}件。` : "") +
    (browserUnavailable ? " 以前のブラウザ内の記録は読み取れないか、保存を確認できません。終了結果を控えてください。" : "");
  const confirmedEmpty = !historyNeedsRefresh && !browserUnavailable && !stored.length && !legacy.length &&
    serverHistoryState.startsWith("受付履歴はまだありません。");
  $("history-intro-description").textContent = confirmedEmpty ?
    "会話が終わり保存されると、ここで用件と対応状況を確認できます。" :
    "用件を選んで内容を確認し、対応状況を管理できます。";
  $("history-action-status").textContent = historyNotice;
  $("history-refresh").disabled = historyBusy;
  $("history-refresh").textContent = historyNeedsRefresh ? "再読み込み" : "更新";
  $("history-name-note").hidden = !stored.length && !legacy.length;
  const unhandled = serverReceptionRecords.filter(record =>
    record.end_reason !== "reception-active" && handlingOf(record).status === "unhandled");
  $("recent-reception").hidden = historyNeedsRefresh || unhandled.length === 0;
  const recent = unhandled.at(-1);
  $("recent-reception-text").textContent = recent ?
    `${unhandled.length}件 · ${customerFieldLabel(recent.fields?.purpose?.state === "confirmed" ?
      "確認済み: " + recent.fields.purpose.value : recent.fields?.purpose?.state === "pending" ?
      "確認待ち: " + recent.fields.purpose.value : "用件未取得", recent.candidate_provenance?.purpose)}` : "";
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
    serverHistoryState = (data.records.length ? `受付履歴: ${data.records.length}件。` : "受付履歴はまだありません。") +
      (data.last_write_status === "failed" ? " 直近の保存は失敗しました。終了結果を控えてください。" : "");
  } catch (_) {
    if (serial !== serverHistoryRequest) return;
    historyNeedsRefresh = true;
    serverHistoryState = "最新の履歴を読み込めませんでした。表示中の内容があれば前回のものです。再読み込みしてください。";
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
  pendingAction = {action, text: action === "proxy-cancel" ? $("private-proxy-input").value : extra.text, revision: extra.revision,
                   binding: lastStatus?.binding && {...lastStatus.binding}};
  pending = true; render(lastStatus);
  control.send(JSON.stringify({action, ...extra, ...(lastStatus?.binding || {})}));
  // Observe actual startup before enabling stop; a separate stop must not
  // overtake a start request that the server hasn't received yet.
  observePendingAction(++actionSerial);
}
let proxyBusyRetry = null;
const HIDDEN_PROXY_TEXT = "［代弁開始後のAI生成文字は非表示］";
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
    label.className = "conversation-label"; label.textContent = `${group.speaker === "caller" ? "相手" : "AI"} / ${ms}`;
    bubble.className = "conversation-bubble";
    for (const [position, part] of group.parts.entries()) {
      // Every hidden delta arrives as the same marker; show it once per run.
      if (part.text === HIDDEN_PROXY_TEXT && group.parts[position - 1]?.text === HIDDEN_PROXY_TEXT) continue;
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
function privateProxyIdentity(s) {
  const binding = s?.binding;
  return s?.entrypoint === "incoming" && typeof binding?.call_record_id === "string" && binding.call_record_id &&
    Number.isSafeInteger(binding.connection_generation) ? JSON.stringify([binding.call_record_id, binding.connection_generation]) : null;
}
function privateProxyReady(s) {
  const identity = privateProxyIdentity(s);
  const authoritative = identity === proxyIdentity ? proxySelectedAuthoritative : null;
  return !!(identity && connected && !pending && authoritative !== false && s?.private_proxy?.selected !== false &&
    s?.private_proxy?.available && s?.binding?.owner === "ai" && s?.state === "mock-ai");
}
function knownStagedProxy(s) {
  return !!(stagedProxy && privateProxyIdentity(s) === stagedProxy.identity &&
    s?.binding?.owner === "ai" && s?.private_proxy?.state === "pending" &&
    s?.private_proxy?.available && s?.private_proxy?.revision === stagedProxy.revision);
}
function acceptBoundStatus(s) {
  const binding = s?.binding, id = binding?.call_record_id, generation = binding?.connection_generation;
  if (typeof id !== "string" || !id || !Number.isSafeInteger(generation)) return true;
  const seen = observedCallBindings.get(id);
  if (seen?.retired || (seen && generation < seen.generation) ||
      (seen && generation === seen.generation && seen.human && binding.owner === "ai")) return false;
  if (latestBoundCall && latestBoundCall !== id) {
    const previous = observedCallBindings.get(latestBoundCall);
    if (previous) previous.retired = true;
  }
  latestBoundCall = id;
  observedCallBindings.set(id, {generation, retired:false,
    human: binding.owner === "human" || !!(seen && generation === seen.generation && seen.human)});
  return true;
}
function callerMicrophoneDisconnected(s) {
  return !!(browserCallerSelected && s?.entrypoint === "incoming" && ["greeting", "mock-ai"].includes(s.state) && s.external_caller?.ready &&
    !(callerBinding && callerStream?.getTracks().some(track => track.readyState === "live")));
}
function endObservationUnconfirmed(s) {
  if (!["ended", "fault"].includes(s?.state) || !s.summary) return false;
  if (s.summary.channel_observation) return !s.summary.channel_observation.ended;
  if (typeof s.summary.sip_bye_confirmed === "boolean") return !s.summary.sip_bye_confirmed;
  return s.summary.end_reason === "end-unconfirmed";
}
function endedObservedForJourney(s) {
  return s?.summary?.channel_observation ?
    s.summary.channel_observation.ended === true : s?.summary?.sip_bye_confirmed === true;
}
function incomingTargetStoppable(s) {
  const b = s?.binding;
  return s?.entrypoint === "incoming" && s.target_attached === true &&
    typeof b?.call_record_id === "string" && !!b.call_record_id &&
    Number.isSafeInteger(b.connection_generation) && ["ai", "human"].includes(b.owner);
}
function incomingMediaProcessesStopped(s) {
  return s?.state === "mock-ai" && incomingTargetStoppable(s) &&
    s.asterisk === false && s.rust === false;
}
function resultTranscriptCopyNotice() {
  return resultTranscriptUncertain ? " 未保存の会話文字はこの結果画面から閲覧できません。" : "";
}
function render(s) {
  if (!s) return;
  trackPhoneCall(s);
  renderPhoneStatus();
  if (!acceptBoundStatus(s)) return;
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
  const proxy = s.private_proxy, identity = privateProxyIdentity(s);
  if (stagedProxy && (identity !== stagedProxy.identity || s.binding?.owner !== "ai" ||
      proxy?.selected === false || ["ended", "fault", "handoff-failed"].includes(s.state) ||
      (Number.isSafeInteger(proxy?.revision) && proxy.revision >= stagedProxy.revision &&
       (proxy.revision !== stagedProxy.revision || proxy.state !== "pending")))) stagedProxy = null;
  if (identity !== proxyIdentity) {
    proxySeenAvailable = false;
    proxySelectedAuthoritative = null;
    proxySelectedForCall = !!(identity && pendingProxySelection);
    if (identity) pendingProxySelection = false;
  }
  if (identity !== proxyIdentity || s.binding?.owner !== "ai" || ["ended", "fault", "handoff-failed"].includes(s.state)) {
    $("private-proxy-input").value = "";
    proxyIdentity = identity;
  }
  if (typeof proxy?.selected === "boolean") proxySelectedAuthoritative = proxy.selected;
  if (identity && proxy?.available && proxySelectedAuthoritative !== false) proxySeenAvailable = true;
  const proxySelected = proxySelectedAuthoritative === null ?
    (proxySelectedForCall || proxySeenAvailable) : proxySelectedAuthoritative;
  $("private-proxy").hidden = !identity || !proxy || !proxySelected;
  placePrivateProxy();
  const showStaged = !!(connected && proxySelected && knownStagedProxy(s));
  $("private-proxy-staged").hidden = !showStaged && proxy?.state !== "pending";
  $("private-proxy-staged").textContent = showStaged ?
    `この画面で保留した未送信の指示: ${stagedProxy.text}` :
    proxy?.state === "pending" ? "未送信の指示を保留中ですが、本文はこの画面では確認できません。" : "";
  const proxyReady = privateProxyReady(s);
  $("private-proxy-input").disabled = !proxyReady;
  const typedProxy = !!$("private-proxy-input").value.trim();
  $("private-proxy-send").disabled = !proxyReady || (!typedProxy && !knownStagedProxy(s));
  if (!proxyReady) proxyCostConfirming = false;
  $("private-proxy-send").textContent = proxyCostConfirming ? "料金に同意して送る" : typedProxy ?
    (proxy?.state === "pending" ? "入力した指示で置き換えて送る" : "指示を送る") :
    knownStagedProxy(s) ? "保留中の指示を送る" : "指示を入力して送る";
  $("private-proxy-cost").classList.toggle("confirming", proxyCostConfirming);
  $("private-proxy-cost").textContent = (proxyCostConfirming ? "初回だけ確認します。" : "") +
    "送ると、この内容と必要な会話文字がOpenAI（Responses）へ送られ、別に料金がかかります" +
    (phoneNormal() ? "（1通話で解釈・審査は合計4回まで）。" : "。") +
    "あなたが書いた文はAIにそのまま渡さず、確認した「相手に伝える文」だけを話させます。";
  $("private-proxy-stage").disabled = !proxyReady || !$("private-proxy-input").value.trim();
  $("private-proxy-hold").disabled = !proxyReady;
  $("private-proxy-hold").textContent = proxy?.held || ["pending", "holding", "uncertain"].includes(proxy?.state) ?
    "発話の保留を再要求" : "発話を保留";
  $("private-proxy-cancel").disabled = !proxyReady || proxy.state === "idle";
  $("private-proxy-cancel").textContent = proxy?.state === "uncertain" || proxy?.uncertain ? "取消を再要求" : "指示を取り消す";
  const proxyStates = {idle: "指示はまだありません。", pending: "未送信の指示を保留中です。送るか取消できます。",
    sent: "指示の送信を要求しました。AIの判断・発話と相手の聴取は未確認です。",
    ready: "指示の判断を受け取りました。発話の送出・相手の聴取は未確認です。",
    requested: "AIに発話を要求しました。送出・相手の聴取・了承は未確認です。",
    holding: "発話を保留中です。再度伝えるには指示を入力して送信を要求してください。送出済み音声は取り消せません。", clarify: "指示の意味を確認できません。書き直してください。",
    failed: "この指示での発話は要求できませんでした。AIの発話は保留中です。" + (proxy?.direct ? "相手が話すと通常の応対に戻ります。" : ""),
    cancelled: "指示を取消しました。発話は保留中です。" + (proxy?.direct ? "相手が話すと通常の応対に戻ります。" : "") + "送信済み処理の取消は未確認です。",
    uncertain: proxy?.direct ? "代弁を止めました。相手が話すと、AIは通常の応対に戻ります。送出済み音声は取り消せません。" :
      "取消結果は未確認です。AIから相手への音声は保留中で、通常の音声は自動再開できません。取消を再要求できますが、結果は別に確認してください。",
    waiting: "指示の判断を受け取りました。以前の音声と区別できないため、発話はまだ要求していません。",
    reviewing: "AIに発話を要求し、確認中です。送出・相手の聴取・了承は未確認です。",
    "not-sent": "確認した音声を時間内に送れませんでした。次の指示、終話、有人交代を選べます。",
    "media-sent": "確認した音声の一部を送出しました。続くAI音声は保留中です。相手の聴取・了承は未確認です。",
    resumed: "相手が話したため、AIは通常の応対に戻りました。", frozen: "AI区間は停止しました。", unavailable: "この通話では非公開指示を利用できません。取消後の音声復帰は未完成です。"};
  const proxyMessage = proxy?.state === "reviewing" && proxy.media_sent
    ? "確認した音声の一部を送出し、続く音声を確認中です。相手の聴取・了承は未確認です。"
    : (proxyStates[proxy?.state] || proxyStates.unavailable);
  $("private-proxy-status").textContent = proxyMessage + (proxy?.uncertain && !proxy.direct && (proxy?.state !== "uncertain" || proxy.recovery_capable) ? (proxy.recovery_capable ?
    " 以前の音声の送出状況は不明で、送出済み音声は取り消せません。" :
    " 過去の送信の完了が不明なため、このAI区間では自動再開できません。") : "");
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
  $("local-note").innerHTML = live ? (injected ? "外線発信なし<br>ローカル試験connector<br>音声ファイル保存なし" : "外線発信なし<br>実API接続要求・課金あり得る<br>音声ファイル保存なし") : "外線発信なし<br>OpenAI接続なし<br>音声ファイル保存なし";
  $("mode-notice").textContent = live ? (injected ? "Live入口をローカル試験connectorで検査中。実API・人の聴取は未検証です。" : "本人が明示したLive試験。実APIへの接続と別backendには費用が生じ得ます。実機・人の聴取は未検証です。") : "実電話・実AIの受付ではありません。合成媒体と架空データによる実験です。";
  $("phone-detail").textContent = incoming ? "実Asterisk · 指定された着信入口" : "実Asterisk · 外線未接続";
  $("ai-kind").textContent = live ? "Live入口" : "模擬AI";
  $("step-ai").textContent = live ? "AI応対" : "模擬AI応対";
  const humanLabel = live ? (["speech", "synthetic"].includes(s.human.mode) ? "人側応対（模擬音声）" : "人側応対") : "模擬人間応対";
  $("step-human").textContent = humanLabel;
  $("audio-note").textContent = live ? "有人交代には別のマイクとブラウザの許可が必要です。交代後の声は相手へ送られます。" : "合成音声ならマイク許可なしで試せます。マイクは任意で、ヘッドホンを使ってください。入力はローカル模擬通話にだけ流れます。";
  $("phone-kind").textContent = incoming ? (s.incoming_technology === "Local" ? "ローカル模擬着信" : `${s.incoming_technology} 着信`) : "模擬SIP";
  $("reception-kind").textContent = incoming && live && !injected ? "" : "（架空データ）";
  $("reception-note").textContent = incoming && live && !injected ? "確認待ちの項目は、内容を確かめて対応してください。" : "これは架空データです。";
  $("reception-diagnostic").textContent = incoming ? receptionProcessingText(privateProxyIdentity(s) ? s.delegation_observation : null) : "";
  $("hangup-note").textContent = incoming ? "終話＝対象channelの終了を観測。PJSIPのBYE応答は受入側では未観測。試験停止は自分の単回受入を中断します。" : "終話＝BYE応答を確認。試験停止＝処理中も自分の試験通話を中断。どちらもconsoleサーバーは残ります。";
  if (incoming && s.scenario) {
    $("scenario").value = s.scenario;
    $("scenario-hint").textContent = live ? "合成音声を選ぶ場合の人側試験素材です。" : "着信runnerが選択した日本語合成発話。文字はmock由来です。";
  }
  if (!["idle", "ended", "fault"].includes(s.state) && ["synthetic", "speech"].includes(audioMode) && audioMode !== syntheticAudioMode(s.scenario)) discardSyntheticAudio();
  const humanDisconnected = s.state === "human" && !s.human.ready;
  const preparationUnconfirmed = s.state === "mock-ai" && s.handoff.startsWith("準備未確認");
  const endUnconfirmed = endObservationUnconfirmed(s), callerDisconnected = callerMicrophoneDisconnected(s);
  $("call-state").textContent = callerDisconnected ? "マイクの接続を確認できません" : humanDisconnected ? "人側の音声が切断" : preparationUnconfirmed ? "交代準備の結果は未確認" : endUnconfirmed ? (s.summary.channel_observation ? "対象channelの終話未確認" : "終話未確認") : live && s.state === "starting" ? "着信を準備中" : live && s.state === "mock-ai" ? "AI応対" : live && s.state === "human" ? humanLabel : stateNames[s.state] || s.state;
  $("state-dot").className = "dot " + (callerDisconnected || humanDisconnected || preparationUnconfirmed || endUnconfirmed || ["fault", "handoff-failed"].includes(s.state) ? "fault" : ["idle", "ended"].includes(s.state) ? "" : "active");
  $("handoff-status").textContent = humanDisconnected ? "媒体切断・AIへ自動復帰しない" : s.handoff.startsWith("成功") ? (live ? "交代：媒体切替を観測" : "模擬交代：媒体切替PASS") : s.handoff;
  $("handoff-detail").textContent = s.old_ai_gated ? `旧AI経路停止 / session: ${s.ai_finalization} / 聴取未確認` : "操作の受理と媒体観測を分離";
  $("audio-status").textContent = s.human.ready ? (s.human.mode === "speech" ? "合成発話・準備済み" : s.human.mode === "synthetic" ? "合成トーン・準備済み" : "マイク・準備済み") : (audio ? "準備中 / 切断" : audioReleased ? "ブラウザ音声解除済み" : "未準備");
  $("ai-detail").textContent = (!incoming && ["idle", "ended", "fault"].includes(s.state) ? "次回: " : "") + s.ai;
  $("audio-detail").textContent = s.human.ready ? "媒体フレーム観測 / 聴取品質未検証" : "マイクは明示操作でのみ取得";
  $("asterisk").textContent = s.asterisk ? "稼働" : "停止";
  $("rust").textContent = s.rust ? "稼働" : "停止";
  $("media").textContent = s.ai_packets || s.human.to_browser ? "フレーム観測" : "未観測";
  $("rx").textContent = s.human.to_browser; $("tx").textContent = s.human.from_browser; $("played").textContent = s.human.played_frames;
  for (const name of ["name", "purpose", "callback"])
    $("field-" + name).textContent = customerFieldLabel(s.fields[name], s.candidate_provenance?.[name]);
  const active = !["idle", "ended", "fault"].includes(s.state) || (incoming && incomingTargetStoppable(s));
  $("scenario").disabled = active || pending;
  $("start").disabled = incoming || !connected || pending || active;
  $("handoff").textContent = s.state === "human" ? (live ? "交代済み" : "模擬交代済み") : (live ? "自分で対応" : "人相当へ模擬交代");
  $("handoff").title = s.state === "human" ? "交代は一方向です。二重交代やAIへの自動復帰はしません。" : "人相当のブラウザ音声を準備してから媒体を切り替えます。";
  $("stop").disabled = !connected || !active || (incoming && !incomingTargetStoppable(s));
  $("stop").textContent = incoming ? "安全停止を要求" : "試験停止";
  document.querySelectorAll("[data-step]").forEach(el => el.classList.toggle("active", !preparationUnconfirmed && !endUnconfirmed && el.dataset.step === s.state));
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
    // Incoming receipts have their own server store. Do not turn a failed
    // current receipt into an apparently old browser-only history entry.
    updateReceptionHistory(incoming ? null : s.summary, $("result-summary").textContent);
  }
  renderJourney(s);
}

// A projection of the existing setup and call state, not an authorization machine.
function beginnerPriceState() {
  if (setupBudget?.mode !== "external-self-confirmation") return "valid";
  const now = Date.now(), expiry = Date.parse("2026-11-16T14:59:59Z");
  if (!Number.isFinite(now) || !Number.isFinite(expiry) || setupBudget?.reason === "price_unknown") return "unknown";
  if (now >= expiry || setupBudget?.reason === "price_expired") return "expired";
  return "valid";
}
function beginnerStartupOutcome(result) {
  if (!result || !["error", "incoming-fault", "incoming-timeout"].includes(result.reason)) return null;
  const d = result.startup_diagnostic;
  if (d?.stage === "connect_attempt" && ["dns", "tls", "connection_refused", "http_rejected"].includes(d.failure))
    return {state: "AIへの接続を完了できませんでした", next: "接続と終了・保存の状態を確認してください。", tone: "error"};
  if (d?.stage === "connect_attempt" && d.failure === "timeout")
    return {state: "AIとの接続状態は未確認です", next: "接続と終了・保存の状態を確認してください。", tone: "warning"};
  if (["ws_established", "session_start_sent"].includes(d?.stage) && d.failure === "timeout")
    return {state: "AIの準備が完了したか確認できません", next: "接続と終了・保存の状態を確認してください。", tone: "warning"};
  return null;
}
function renderJourney(s = lastStatus) {
  const incoming = s?.entrypoint === "incoming";
  const live = incoming && s?.incoming_mode === "live";
  const injected = live && s?.connector_kind === "injected-test";
  const active = !!s && (!["idle", "ended", "fault"].includes(s.state) || (incoming && incomingTargetStoppable(s)));
  const mockPreparationOverlap = !incoming && active && setupPhase === "prepared";
  // Setup falls back to the retained mock console until an incoming console
  // exists. Hide an earlier inactive result, not a mock still needing control.
  const callView = !incoming && !active && (setupPhase !== "idle" || setupBusy) ? null : s;
  // The runner retains an incoming fault even when startup failed before a
  // call could produce a summary. Do not confuse that with an admitted call's
  // end observation or replace an unrelated setup-operation error.
  const startupOutcome = setupPhase === "finished" && !setupFailure &&
    (!callView || (incoming && callView.state === "fault" && !callView.summary)) ?
    beginnerStartupOutcome(setupResult) : null;
  document.body.dataset.callView = String(!!callView);
  document.body.dataset.callDetails = String(active || !!callView?.transcript);
  const humanDisconnected = callView?.state === "human" && !callView.human?.ready;
  $("human-audio-retry").hidden = !humanDisconnected;
  const handoffFailed = callView?.state === "handoff-failed";
  const mediaProcessesStopped = incomingMediaProcessesStopped(callView);
  const endUnconfirmed = endObservationUnconfirmed(callView);
  const preparationUnconfirmed = callView?.state === "mock-ai" && callView.handoff?.startsWith("準備未確認");
  const preparationFailed = callView?.state === "mock-ai" && callView.handoff?.startsWith("準備失敗");
  const callerDisconnected = callerMicrophoneDisconnected(callView);
  const canTry = !!s && !incoming && connected && !pending && !active && setupPhase === "idle" && !setupBusy &&
    !beginnerError && !setupFailure && $("beginner-confirm").hidden;
  document.body.dataset.confirming = String(!$("beginner-confirm").hidden);
  // ConsoleSwitch permits only mock stop while a separate setup is prepared.
  // Recompute here as either the setup or the call channel may arrive first.
  const targetStoppable = incomingTargetStoppable(s);
  $("handoff").disabled = !connected || pending || s?.state !== "mock-ai" || mockPreparationOverlap ||
    (incoming && !targetStoppable);
  document.body.dataset.detachedIncoming = String(incoming && !targetStoppable);
  $("hangup").disabled = !connected || pending || !active || s?.state === "ending" || mockPreparationOverlap ||
    (incoming && !targetStoppable);
  document.body.dataset.standardEnd = String(incoming && targetStoppable && connected && !pending &&
    ["greeting", "mock-ai", "human", "handoff-failed", "fault"].includes(s?.state));
  document.body.dataset.preparation = String((!active && (setupPhase !== "idle" || setupBusy)) ||
    (browserCallerSelected && s?.state === "starting" && !s?.external_caller?.ready));
  document.body.dataset.canHandoff = String(s?.state === "mock-ai");
  document.body.dataset.endInProgress = String(s?.state === "ending");
  document.body.dataset.showHumanAudio = String(s?.state === "mock-ai" || (s?.state === "human" && !s?.human?.ready));
  $("conversation-title").textContent = s?.state === "human" ? "交代前のAI応対文字" : "AI応対中の会話文字";
  document.body.dataset.showEmergency = String(active && (!incoming || targetStoppable) &&
    (pending || s?.state === "ending" || handoffFailed || humanDisconnected || callerDisconnected ||
     (incoming && targetStoppable && (!["greeting", "mock-ai", "human"].includes(s.state) ||
       (s.asterisk === false && s.rust === false)))));
  placeStopControl();
  $("example").disabled = $("correction").disabled = incoming || !connected || pending ||
    s?.state !== "mock-ai" || mockPreparationOverlap;
  $("start").hidden = !$("beginner-confirm").hidden;
  $("try-reason").hidden = !$("beginner-confirm").hidden;
  $("start").disabled = !canTry;
  $("start").classList.toggle("primary", false);
  document.body.dataset.callActive = String(active);
  const price = beginnerPriceState();
  $("beginner-expiry").textContent = setupBudget?.mode !== "external-self-confirmation" ?
    "音声や受付処理は有料です。料金はアプリ外で管理してください。アプリは金額上限を保証しません。" : price === "expired" ?
    "価格根拠の期限（2026年11月16日23時59分59秒・日本時間）が切れたため、今は開始できません。同意しても解除されません。" :
    price === "unknown" ? "価格根拠の期限を確認できないため開始できません。期限は2026年11月16日23時59分59秒（日本時間）です。同意しても解除されません。" :
    "価格根拠の期限は2026年11月16日23時59分59秒（日本時間）です。期限切れ・不明の場合は、同意しても開始できません。";
  const keyCaptured = ["prepared", "starting", "running", "stopping"].includes(setupPhase);
  $("beginner-key").textContent = keyCaptured ? "今回のキーは形式を確認しています。認証・接続は別です。" :
    ({saved: "キーは保存済みです。再入力は不要です。", not_saved: "キーはまだ保存されていません。キーの設定が必要です。",
      unavailable: "キーの保存状態を確認できません。"}[setupKeyState] || "キーの保存状態を確認できません。");
  $("beginner-key-settings").hidden = keyCaptured || setupKeyState === "saved";
  const stoppable = active || setupBusy || ["prepared", "starting", "running", "stopping"].includes(setupPhase);
  document.body.dataset.workActive = String(stoppable);
  const terminal = !!callView?.summary || ["ended", "fault"].includes(callView?.state) || setupPhase === "finished";
  if (!terminal) $("beginner-result").hidden = true;
  document.body.dataset.resultOpen = String(!$("beginner-result").hidden);
  const rearmed = incoming && setupPhase === "idle" && ["ended", "fault"].includes(callView?.state) &&
    !!setupRearmedBinding && callView?.binding?.call_record_id === setupRearmedBinding.call_record_id &&
    callView?.binding?.connection_generation === setupRearmedBinding.connection_generation &&
    callView.history_save === "saved" && callView.transcript_save === "saved" &&
    endedObservedForJourney(callView) && !endUnconfirmed;
  document.body.dataset.rearmed = String(rearmed);
  // A safely rearmed incoming result remains available, but is not a gate to
  // the next explicit start. Unsaved/unrecovered results stay in "finished".
  const reviewBeforeStart = terminal && (incoming || setupPhase === "finished") && !rearmed;
  document.body.dataset.reviewResult = String(reviewBeforeStart);
  const problem = !!beginnerError || setupFailure;
  const foreignPreparation = setupPhase === "prepared" && !setupOwnsPreparation && !active;
  const blockedExternalSlot = !setupTestBackend && ["external-self-confirmation", "browser-user-operation"].includes(setupBudget?.mode) &&
    setupBudget?.allowed === false;
  const usedExternalSlot = blockedExternalSlot && setupBudget?.reason === "already_used";
  const preparedNavigation = "上の「受付」「受付履歴」「設定」は開けます。画面の切り替えは準備の中止ではありません。";
  const preparedNext = () => {
    const ownerAction = setupOwnsPreparation ?
      "「接続を中止する」でこの画面の準備を中止できます。" :
      "この画面からは開始や取消ができません。準備した画面で状態を確認してください。";
    const usedNote = usedExternalSlot ? "中止しても使用済みの単回枠は戻りません。" : "";
    return `${$("api-start-reason").textContent} ${ownerAction} ${usedNote} ${preparedNavigation} 準備が解除され、条件が整ってボタンが有効なら、設定の技術情報から「非課金の模擬体験」を使えます。`;
  };
  if (setupPhase !== "idle") wizardForced = false;
  const wizardOpen = connected && !!setupToken && !!s && setupPhase === "idle" && !active && !reviewBeforeStart &&
    !problem && !beginnerAutoStart && !beginnerCancelRequested && $("beginner-confirm").hidden &&
    $("beginner-result").hidden && (!terminal || wizardForced);
  wizardRender(wizardOpen);
  $("phone-return").hidden = !(phoneNormal() && setupPhase === "finished");
  $("phone-return").classList.toggle("primary", !$("phone-return").hidden);
  $("phone-return").disabled = setupBusy || !setupToken;
  $("beginner-start").hidden = stoppable || reviewBeforeStart || problem || !$("beginner-confirm").hidden;
  $("beginner-start").disabled = !connected || !setupToken || !s || stoppable || reviewBeforeStart || problem;
  $("beginner-phone").disabled = !connected || !setupToken || !s || stoppable || reviewBeforeStart || problem || !$("beginner-confirm").hidden;
  $("settings-pc-start").disabled = $("beginner-start").hidden || $("beginner-start").disabled;
  const detachedIncoming = incoming && ["greeting", "mock-ai", "preparing", "human", "handoff-failed", "incoming-media-lost", "ending", "ended", "fault"].includes(s?.state) && !targetStoppable;
  $("beginner-stop").hidden = !stoppable || foreignPreparation || detachedIncoming;
  $("beginner-stop").disabled = beginnerCancelRequested || foreignPreparation || (!setupToken && !connected);
  $("beginner-stop").textContent = incoming && ["greeting", "mock-ai", "human", "handoff-failed", "fault"].includes(s?.state) ?
    "会話を終える" : !incoming && active && setupPhase === "prepared" ? "模擬体験を停止する" :
    phoneNormal() && ["starting", "running"].includes(setupPhase) ? "待受を止める" : "接続を中止する";
  $("beginner-stop").classList.toggle("primary", document.body.dataset.standardEnd === "true");
  $("beginner-stop").classList.toggle("danger", document.body.dataset.standardEnd !== "true");
  $("beginner-mic").hidden = !(browserCallerSelected && s?.external_caller?.available && !callerBinding && !beginnerCancelRequested);
  $("beginner-mic").disabled = $("caller-microphone").disabled;
  document.body.dataset.precall = String(browserCallerSelected && !s?.external_caller?.ready &&
    !targetStoppable && $("hangup").disabled && !["ended", "fault", "human", "handoff-failed"].includes(s?.state));
  // Only hide the empty pre-call card when the status positively establishes
  // that it contains no reception or conversation to preserve.
  const noFields = !!s?.fields && ["name", "purpose", "callback"].every(name => s.fields[name] === "未取得");
  const noTranscript = !s?.transcript || (Array.isArray(s.transcript.fragments) &&
    s.transcript.fragments.length === 0 && s.transcript.received_count === 0 && s.transcript.late_count === 0);
  document.body.dataset.emptyPrecall = String(document.body.dataset.precall === "true" &&
    noFields && noTranscript && !s?.summary && $("private-proxy").hidden &&
    !$("private-proxy-input").value.trim() && !stagedProxy);
  $("beginner-results").hidden = !terminal || !$("beginner-result").hidden;
  const phoneFinished = phoneNormal() && setupPhase === "finished";
  $("beginner-results").classList.toggle("primary", reviewBeforeStart && !active && !phoneFinished);
  $("journey-history").hidden = stoppable || !$("beginner-confirm").hidden || !$("beginner-result").hidden;
  $("beginner-results").setAttribute("aria-expanded", String(!$("beginner-result").hidden));
  $("beginner-result-collapse").setAttribute("aria-expanded", String(!$("beginner-result").hidden));
  $("end-recheck").hidden = !endUnconfirmed;
  const checkIdentity = endUnconfirmed ? JSON.stringify([callView?.binding?.call_record_id,
    callView?.binding?.connection_generation, callView?.binding?.owner]) : null;
  if (checkIdentity !== endCheckIdentity) { endCheckIdentity = checkIdentity; $("end-recheck-feedback").textContent = ""; }
  $("beginner-reset").hidden = setupPhase !== "finished";
  const resultIdentity = terminal ? JSON.stringify([setupPhase, callView?.binding?.call_record_id ||
    callView?.summary?.identifiers?.call_record_id || null, callView?.binding?.connection_generation ?? null,
    callView?.history_save, callView?.transcript_save, callView?.fields, callView?.summary?.fields,
    callView?.transcript?.revision, callView?.transcript?.fragments]) : null;
  if (resultIdentity !== resultReviewIdentity) {
    resultReviewIdentity = resultIdentity;
    $("result-unsaved-ack").checked = false;
  }
  const resultUncertain = terminal && (!callView || callView.history_save !== "saved" || callView.transcript_save !== "saved");
  $("result-unsaved-review").hidden = !resultUncertain;
  // Collapse only the previously saved, safely rearmed result. In particular,
  // hiding a result is never an acknowledgement of unsaved content.
  $("beginner-result-collapse").hidden = !rearmed || resultUncertain || endUnconfirmed;
  $("beginner-result").dataset.tone = !terminal ? "neutral" :
    callView?.history_save === "failed" || callView?.transcript_save === "failed" ? "error" :
    resultUncertain || endUnconfirmed || !endedObservedForJourney(callView) ? "warning" : "success";
  const needsReview = resultUncertain && !$("result-unsaved-ack").checked;
  $("beginner-reset").disabled = setupBusy || !setupToken || endUnconfirmed || needsReview;
  $("api-reset").disabled = setupPhase !== "finished" || $("beginner-reset").disabled;
  $("api-reset-reason").textContent = setupPhase === "finished" && endUnconfirmed ?
    "終了未確認のため、接続先で状態を確認してください。" :
    setupPhase === "finished" && needsReview ?
    "受付へ戻り、未保存の受付内容と会話文字を控えるか、破棄を確認してください。" : "";
  const hasKey = setupKeyState === "saved" || !!$("api-key").value.trim();
  const ready = connected && setupToken && setupPhase === "idle" && !setupBusy && !active && hasKey && price === "valid";
  $("settings-pc-reason").textContent = !connected || !setupToken ? "画面との接続を確認してください。" :
    !hasKey ? "開始にはキーの入力または保存済みキーが必要です。" :
    reviewBeforeStart ? "受付結果を確認してから開始画面に戻ってください。" :
    stoppable ? "現在の会話または準備が終わるまで開始できません。" :
    problem ? "受付画面で直前の操作を確認してください。" :
    price !== "valid" ? "価格根拠の期限切れ・不明のため開始できません。" :
    "";
  $("beginner-confirm-start").disabled = !ready || blockedExternalSlot || !$("beginner-terms").checked || !$("beginner-cost").checked;
  $("beginner-confirm-reason").textContent = price !== "valid" ? "価格根拠の期限切れ・不明のため開始できません。" :
    usedExternalSlot ? "ブラウザ相手役の単回枠は使用済みです。キーを再入力しても解除されません。" :
    blockedExternalSlot ? $("api-start-reason").textContent :
    !hasKey ? "先にキーの設定が必要です。" : !ready ? "画面と現在の試験状態を確認してください。" :
    "両方を確認してから開始できます。";
  let state = "会話はまだ始まっていません", next = "未対応の用件は受付履歴で確認できます。PCでの確認は設定から始められます。", tone = "neutral";
  let phoneStandbyDisplayed = false;
  if (!connected || !setupToken) {
    state = "画面との接続を確認できません";
    next = "接続が切れても会話が終わったとは限りません。画面を開き直して状態を確認してください。";
    tone = "warning";
  } else if (beginnerCancelRequested || setupPhase === "stopping" || s?.state === "ending") {
    state = "終了を処理しています"; next = incoming && !targetStoppable ?
      "この画面では終了の操作や確認はできません。表示中の内容を保全し、接続先で状態を確認してください。" :
      "会話や保存の終了確認を待っています。";
  } else if (handoffFailed) {
    state = "交代未成立・AI停止中";
    tone = "error";
    next = incoming ? (targetStoppable ?
      "AIへは自動復帰しません。まず「会話を終える」で終了を要求してください。通常の終話ができない時は「安全停止を要求」を使えます。終了は別に確認してください。" :
      "AIへは自動復帰しません。操作対象を確認できないため、未保存の内容を保全し、接続先で状態を確認してください。") :
      "AIへは自動復帰しません。「終話」または「試験停止」で会話を終了してください。";
  } else if (beginnerError) {
    const firstSentence = beginnerError.indexOf("。");
    state = (firstSentence < 0 ? beginnerError : beginnerError.slice(0, firstSentence)) || "操作を確認できませんでした";
    next = firstSentence < 0 ? beginnerError : beginnerError.slice(firstSentence + 1) || beginnerError;
    tone = /未確認|確認できません|確認できない/.test(state) ? "warning" :
      /失敗|できませんでした|送れませんでした/.test(state) ? "error" : "warning";
    if (state === "接続を完了できませんでした") {
      next = incoming && targetStoppable && connected && !$("stop").disabled ?
        "「安全停止を要求」で対象の通話に停止を要求できます。実際の終了は別に確認してください。" :
        !$("beginner-results").hidden ?
          "「受付結果を見る」で今回表示できる内容と保存状態を確認してください。通話先の状態は接続先で確認してください。" :
          "設定と接続先で状態を確認してください。この画面からは通話先の終了を確認できません。";
    }
  } else if (mediaProcessesStopped) {
    state = "応対の状態を確認してください";
    tone = "warning";
    next = "まず「会話を終える」で終了を要求してください。通常の終話ができない時は「安全停止を要求」を使えます。終了は別に確認してください。";
  } else if (foreignPreparation) {
    state = "別の画面で準備中です";
    next = preparedNext();
  } else if (preparationUnconfirmed) {
    state = "交代準備の結果は未確認です";
    tone = "warning";
    next = incoming && !targetStoppable ?
      "交代は実行しておらず、AIは停止していません。操作対象を確認できないため接続先で状態を確認してください。" :
      `交代は実行しておらず、AIは停止していません。通話の状態を確認し、「${$("handoff").textContent}」を再度選ぶか${incoming ? "「会話を終える」" : "「終話」"}を選んでください。`;
  } else if (preparationFailed) {
    state = "交代の準備に失敗しました";
    tone = "error";
    next = `交代は実行せず、元のAI応対を維持します。通話の状態を確認し、「${$("handoff").textContent}」を再度選ぶか${incoming ? "「会話を終える」" : "「終話」"}を選んでください。`;
  } else if (humanDisconnected) {
    state = "音声が切断しています";
    next = incoming ? (targetStoppable ?
      "AIへは自動復帰しません。続けるには音声を準備し直してください。終えるには「会話を終える」で終了を要求し、終了を別に確認してください。" :
      "AIへは自動復帰しません。操作対象を確認できません。未保存の内容を保全し、接続先で状態を確認してください。") :
      "AIへは自動復帰しません。音声を準備し直すか「終話」で状態を確認してください。";
    tone = "warning";
  } else if (callView?.state === "human") {
    state = incoming ? "自分で対応中です" : "別のお試しで人側へ交代済みです";
    next = incoming ? "AIへは自動復帰しません。会話を終えるまで自分で対応できます。" : "別のお試しの通話状態を確認してください。";
  } else if (startupOutcome) {
    ({state, next, tone} = startupOutcome);
    if (incoming && targetStoppable && connected && !pending)
      next = "まず「会話を終える」で終了を要求してください。通常の終話ができない時は「安全停止を要求」を使えます。実際の終了は別に確認してください。";
    else if (endUnconfirmed)
      next = "「終了記録を再確認」で画面の記録を確認できます。通話先の終了は接続先でも確認してください。";
    else
      next = "「受付結果を見る」で今回の内容と保存状態を確認してください。通話先の状態は接続先で確認してください。";
  } else if ((callView?.state === "fault" && !rearmed) || setupFailure) {
    state = endUnconfirmed ? "会話が終わったか確認できません" : "会話または操作を完了できませんでした";
    tone = endUnconfirmed ? "warning" : "error";
    next = incoming && targetStoppable && connected && !pending ?
      "まず「会話を終える」で終了を要求してください。通常の終話ができない時は「安全停止を要求」を使えます。終了は別に確認してください。" :
      incoming && !targetStoppable && !endUnconfirmed ?
      "この画面では終了の操作や確認はできません。表示中の内容を保全し、接続先で状態を確認してください。" :
      setupPhase === "prepared" && !active ? preparedNext() :
      endUnconfirmed ? "画面の記録は再確認できますが、切り離し後の通話先の終了は確認できません。接続先で確認してください。" :
      "接続と終了結果を確認してください。保存できたとは限りません。";
  } else if (setupPhase === "finished" && !callView) {
    state = "今回の会話の状態は未確認です";
    next = "今回の通話状態を取得できません。受付できたとは限りません。「受付結果を見る」で保存状態も確認してください。";
    tone = "warning";
  } else if (terminal && setupPhase !== "prepared") {
    state = endUnconfirmed ? "会話が終わったか確認できません" : "会話の終了を確認しています";
    if (callView?.summary?.channel_observation ? callView.summary.channel_observation.ended : callView?.summary?.sip_bye_confirmed) state = "会話は終了しました";
    next = callView?.history_save === "saving" || callView?.transcript_save === "open" ?
      "受付結果や会話文字を処理中です。「受付結果を見る」で現在の状態を確認できます。" :
      "「受付結果を見る」で内容と保存状態を確認してください。";
    if (!$("beginner-result").hidden) next = endUnconfirmed ?
      "終了は未確認です。画面の記録だけでは通話先の終了を確認できません。接続先で確認してください。" : "受付結果と保存状態を表示しています。";
    if (rearmed) {
      state = "次の会話を始められます";
      next = (callView?.state === "fault" ?
        "前の通話は媒体障害で終了しました。結果の保存と回収は確認済みです。" : "") +
        ($("beginner-result").hidden ? "直前の結果は「受付結果を見る」から確認できます。" : "直前の結果を表示しています。") +
        "次の会話は自分で開始するまで接続しません。";
    }
    if (!incoming && setupPhase === "idle") {
      state = endUnconfirmed ? "模擬体験の終話は未確認です" : "模擬体験は終了しました";
      next = "模擬の結果は「受付結果を見る」へ。 " + (blockedExternalSlot ?
        $("api-start-reason").textContent : "「このPCで会話する」から次の会話を始められます。");
    }
    tone = endUnconfirmed || resultUncertain || callView?.state === "fault" ? "warning" :
      endedObservedForJourney(callView) ? "success" : "warning";
  } else if (stoppable) {
    const localCallerLive = !!callerBinding && !!callerStream?.getTracks().some(track => track.readyState === "live");
    if (incoming && ["greeting", "mock-ai"].includes(s?.state) && s?.external_caller?.ready &&
        (!browserCallerSelected || localCallerLive)) {
      const privateNote = selectedProvider() === "gemini" ? "Geminiでは文字による代弁を使えません。" :
        s.private_proxy?.selected === false ||
        (privateProxyIdentity(s) === proxyIdentity && proxySelectedAuthoritative === false) ?
        (s.binding?.owner === "ai" ? "この設定（用件の整理なし等）では文字による代弁を使えません。" : "") :
        privateProxyReady(s) ? "必要に応じてAIに指示できます。" :
        s.private_proxy?.available ? "AIへの指示は指示欄で状態を確認してください。" : "";
      state = "AIが応対中です"; next = `${browserCallerSelected && injected ? "相手役が用件を話せます。" : "会話の状態を確認できます。"}${privateNote}`;
    } else if (callerDisconnected) {
      state = "マイクの接続を確認できません"; next = "音声が途切れた可能性があります。会話を終了し、接続状態を確認してください。";
      tone = "warning";
    } else if (!incoming && (callView?.state === "mock-ai" || (setupPhase === "prepared" && active))) {
      state = "別の模擬体験で応対中です"; next = "模擬体験の通話状態を確認できます。";
    } else if (browserCallerSelected && callerBinding && !s?.external_caller?.ready) {
      state = "マイクを準備中です"; next = "ブラウザに許可を求められたら、確認してください。中止もできます。";
    } else if (browserCallerSelected && s?.external_caller?.available && !callerBinding) {
      state = "マイクの接続を待っています"; next = "「このPCのマイクを準備する」を押し、ブラウザで許可してください。";
    } else if (setupPhase === "prepared" && !beginnerAutoStart && !setupBusy) {
      const canStartPrepared = !$("api-start").disabled || (!$("api-start-test").hidden && !$("api-start-test").disabled);
      state = canStartPrepared ? "開始の準備ができました" : "開始できません";
      const startNote = setupTestBackend ? "詳細設定の「非課金のローカル試験を開始」を押すまで接続しません。" :
        "詳細設定の「今回1回だけ実API試験を開始」を押すまで接続しません。マイクの取得はその後の別操作です。";
      next = (canStartPrepared ? startNote + " " : "") + preparedNext();
    } else if (phoneNormal() && (phoneWaiting || (fixedSelected() && fixedLine?.active)) && setupPhase === "starting" && !setupBusy && !active) {
      state = fixedSelected() ? "固定電話の着信を待っています" : "スマホの着信を待っています";
      next = fixedSelected() ? "本人が出なければ、設定した秒数のあとAIが出ます。" :
        "着信ごとにPCへの転送可否を確認し、転送できない場合は応答しません。";
      phoneStandbyDisplayed = true;
    } else {
      state = "接続・準備中です"; next = "準備が終わるまでお待ちください。中止できます。";
    }
  } else if (beginnerCancelled) {
    state = "接続を中止しました"; next = "会話が始まったかどうかは終了結果も確認してください。";
    if (blockedExternalSlot) next += ` ${$("api-start-reason").textContent}`;
  } else if (setupPhase === "idle" && blockedExternalSlot) {
    state = "AI受付を開始できません";
    next = `${$("api-start-reason").textContent} 上の「受付履歴」「設定」を開けます。`;
    tone = "warning";
  } else if (price !== "valid") {
    state = "会話は未開始です"; next = "価格根拠の期限切れ・不明のため、今は開始できません。同意しても解除されません。";
    tone = "warning";
  }
  if (mockPreparationOverlap && connected && setupToken && !beginnerError &&
      !beginnerCancelRequested && s?.state !== "ending") {
    const warning = handoffFailed || humanDisconnected ? "AIへは自動復帰しません。" :
      preparationUnconfirmed ? "交代は実行しておらず、AIは停止していません。" :
      preparationFailed ? "交代は実行せず、元のAI応対を維持します。" : "";
    next = `${warning}別の開始前の準備も保持されています。この模擬通話は「模擬体験を停止する」で停止できます。準備は中止しません。準備の開始・取消は準備した画面で行ってください。`;
  }
  if (endUnconfirmed && $("end-recheck-feedback").textContent) next = "終了は未確認です。";
  const phoneView = phoneStatusView();
  if (phoneView) {state = phoneView.title; next = phoneView.next; if (phoneView.warning) tone = "warning";}
  $("journey-state").textContent = state;
  $("journey-next").textContent = next;
  document.body.dataset.journeyTone = tone;
  $("activity-banner").hidden = !stoppable && !phoneView?.warning;
  $("activity-state").textContent = state;
  $("activity-detail").textContent = phoneView ? phoneView.brief || phoneView.next : callerDisconnected || mockPreparationOverlap || handoffFailed || mediaProcessesStopped || preparationUnconfirmed || preparationFailed ||
    beginnerCancelRequested || setupPhase === "stopping" || s?.state === "ending" ? next :
    phoneStandbyDisplayed ? `${next} 画面を切り替えても待受は続きます。` :
    setupPhase === "prepared" ? (active ?
      "準備と別のお試しの状態を確認してください。画面を切り替えても準備は中止されません。" :
      "この準備では会話はまだ始まっていません。画面を切り替えても準備は中止されません。") :
    "画面を切り替えても会話は続きます。";
  $("beginner-problem").hidden = !problem;
  $("beginner-acknowledge").disabled = stoppable || !connected || !setupToken || setupPhase !== "idle";
  $("mode-tag").textContent = state;
  $("try-reason").textContent = canTry ? "合成音と架空データの模擬体験です。" : "試験中は二重に開始できません。";
  $("journey-link").href = "#call-panel"; $("journey-link").textContent = "受付へ戻る";
  $("handoff-reason").textContent = !connected ? "画面を再接続してください。" : pending ? "操作の完了を待ってください。" : humanDisconnected ? "音声が切断しています。音声を再準備して確認するか終話してください。AIへは自動復帰しません。" : s?.state === "human" ? "交代済みです。AIへは自動復帰しません。" : s?.state !== "mock-ai" ? "AI応対中に使えます。" : preparationUnconfirmed ? "準備応答は未確認です。通話の状態を確認して再試行または終話してください。" : !s.human.ready ? (callerBinding ? `${live && !injected ? "発信者" : "相手役"}と同じマイクは同時に使えません。交代には別の音声準備が必要です。` : "自分の声で話します。AIには戻りません。先に下で音声を準備します。") : "押すと自分の声で話します。AIには戻りません。";
  if (preparationUnconfirmed || preparationFailed) $("handoff-reason").textContent = "";
  $("hangup-reason").textContent = incoming && !targetStoppable ? "操作対象を確認できません。接続先で状態を確認してください。" :
    !active ? "通話が始まると使えます。" : pending ? `操作の完了を待つか、${incoming ? "安全停止を要求" : "試験停止"}を選んでください。` : "この通話を通常の手順で終了します。";
  if (mockPreparationOverlap) {
    $("handoff-reason").textContent = $("hangup-reason").textContent =
      "別の開始前の準備があるため、この模擬通話は「模擬体験を停止する」または「試験停止」で停止してください。";
  }
  $("stop-reason").textContent = !active ? "動作中の通話はありません。" :
    incoming && !targetStoppable ? "操作対象を確認できません。接続先で状態を確認してください。" :
    incoming ? "通常の終話ができない時などに対象通話へ停止を要求します。実際の終了は別に確認が必要です。" : "準備中・処理中も自分の試験を中断できます。";
  for (const name of ["name", "purpose", "callback"])
    $("beginner-" + name).textContent = customerFieldLabel(callView?.fields?.[name] || callView?.summary?.fields?.[name] || "未取得", callView?.candidate_provenance?.[name]);
  const endedObserved = endedObservedForJourney(callView);
  $("beginner-result-state").textContent = !terminal ? "会話はまだ終了していません。" :
    callView?.state === "fault" && endedObserved ? "会話を正常に終了できませんでした。" :
    !endedObserved || endUnconfirmed ? "会話の終了は未確認です。" : "会話は終了しました。";
  $("beginner-save").textContent = !incoming ? "この受付の保存状態は確認できません。" :
    s.history_save === "saved" ? (s.summary ? "受付結果は保存されました。" : "会話中の内容は保存済みですが、終了後の結果はまだ確認できません。") :
    s.history_save === "saving" ? "受付結果を保存中です。まだ保存完了ではありません。" :
    s.history_save === "failed" ? "受付結果の保存に失敗しました。画面の内容を控えてください。" :
    s.history_save === "incomplete" ? "受付結果の保存は未完了です。画面の内容を控えてください。" :
    s.history_save === "not-attempted" ? "受付結果の保存は開始されていません。" : "受付結果の保存状態は確認できません。";
  $("beginner-field-guidance").textContent = "";
  if (incoming && terminal) {
    const labels = ["name", "purpose", "callback"].map(name => callView?.fields?.[name] ?? callView?.summary?.fields?.[name]);
    if (labels.some(label => typeof label !== "string"))
      $("beginner-field-guidance").textContent = "受付項目の状態は未確認です。内容を確認してください。";
    else if (labels.some(label => label === "未取得" || label.startsWith("確認待ち")))
      $("beginner-field-guidance").textContent = "未取得・確認待ちの項目は人が確認してください。この画面では訂正できません。";
  }
  const transcriptSave = ({saved: "AI区間で受信した会話文字は保存済みです。",
    open: "AI区間の会話文字を記録中です。保存はまだ完了していません。", incomplete: "AI区間の会話文字の保存は未完了で、欠落の可能性があります。",
    failed: "AI区間の会話文字の保存に失敗しました。", "not-attempted": "AI区間の会話文字の保存は開始されていません。"})[callView?.transcript_save] || "AI区間の会話文字の保存状態は確認できません。";
  $("beginner-transcript").textContent = `${transcriptSave}${callView?.transcript_coverage || callView?.transcript_save ? transcriptCoverageText(callView.transcript_coverage) : ""}${callView?.transcript_save === "saved" ? " 音声や実際の聴取の証明ではありません。" : ""}`;
  $("beginner-transcript-brief").textContent = ({saved: "AI応対中に取得した会話文字：保存済み", open: "AI応対中に取得した会話文字：保存中",
    incomplete: "AI応対中に取得した会話文字：保存未完了", failed: "AI応対中に取得した会話文字：保存に失敗",
    "not-attempted": "AI応対中に取得した会話文字：保存未開始"})[callView?.transcript_save] || "AI応対中に取得した会話文字：保存状態は未確認";
  $("beginner-history").textContent = ({
    saved: "受付履歴で保存内容を確認", failed: "受付履歴を開く（今回の保存は失敗）",
    "not-attempted": "受付履歴を開く（今回の保存は未開始）", incomplete: "受付履歴を開く（今回の保存は未完了）",
    saving: "受付履歴を開く（今回の保存中）"
  })[callView?.history_save] || "受付履歴を開く（今回の保存は未確認）";
  const copyAvailable = typeof navigator.clipboard?.writeText === "function";
  resultTranscriptUncertain = callView?.transcript_save !== "saved";
  const copyIdentity = JSON.stringify([callView?.binding?.call_record_id || callView?.summary?.identifiers?.call_record_id || null,
    ...["name", "purpose", "callback"].map(name => $("beginner-" + name).textContent), copyAvailable, callView?.transcript_save]);
  $("result-copy").hidden = !copyAvailable;
  if (copyIdentity !== resultCopyIdentity) {
    resultCopyIdentity = copyIdentity;
    $("result-copy").textContent = "表示中の受付内容をコピー";
    $("result-copy-feedback").textContent = (copyAvailable ?
      "コピーは表示中の受付内容のみです。会話文字は含まれません。" :
      "コピー機能を利用できません。表示中の受付内容を控えてください。") + resultTranscriptCopyNotice();
  }
}

// Reorder existing nodes, rather than duplicating controls or their handlers.
const workspaceContent = $("other-features"), callColumns = document.querySelector("#call-panel")?.parentElement;
const journeyActions = document.querySelector("#call-panel .call-actions");
if (journeyActions && $("journey").insertBefore)
  $("journey").insertBefore(journeyActions, $("recent-reception"));
if (workspaceContent.insertBefore && callColumns) {
  workspaceContent.insertBefore($("api-panel"), $("phone-setup"));
  workspaceContent.insertBefore($("settings-pc-check"), $("phone-setup"));
  workspaceContent.insertBefore($("dots-try"), callColumns);
  workspaceContent.insertBefore($("mode-notice"), callColumns);
}
// The phone standby and call screen belongs to reception, where it was started.
const nextState = document.querySelector("#journey .next-state");
if (nextState && $("journey").insertBefore) $("journey").insertBefore($("phone-state-card"), nextState);
function placeStopControl() {
  const inCall = document.body.dataset.view === "reception" && document.body.dataset.standardEnd === "true";
  const inPreparation = document.body.dataset.view === "reception" && document.body.dataset.preparation === "true" && !inCall;
  const destination = $(inCall ? "call-end-slot" : inPreparation ? "preparation-stop-slot" : "activity-actions");
  if ($("beginner-stop").parentElement !== destination) destination.append($("beginner-stop"));
  // Say what the main call button does to the phone, right under it.
  const reason = $("call-end-reason");
  if (reason) {
    if (reason.parentElement !== destination) destination.append(reason);
    reason.hidden = !inCall || document.body.dataset.phoneNormal !== "true";
  }
}
// Both views share one call-bound composer. Don't reparent a focused input
// on transcript or status updates; doing so interrupts typing.
function placePrivateProxy() {
  const panel = $("private-proxy"), card = $("phone-state-card"), conversation = $("conversation");
  if (document.body.dataset.view === "reception" && document.body.dataset.phoneNormal === "true" &&
      !card.hidden && !panel.hidden && lastStatus?.state === "mock-ai" && lastStatus.binding?.owner === "ai") {
    if (card.nextElementSibling !== panel) card.parentElement?.insertBefore(panel, card.nextSibling);
  } else if (panel.parentElement !== conversation.parentElement) {
    conversation.parentElement?.insertBefore(panel, conversation);
  }
}
function showWorkspace(view) {
  if (!["reception", "history", "settings"].includes(view)) return;
  if (document.body.dataset.workActive !== "true") document.body.dataset.phoneSetup = "false";
  document.body.dataset.view = view;
  placePrivateProxy();
  const audioHome = view === "reception" ? $("journey") : $("call-panel");
  const audioBefore = view === "reception" ? $("recent-reception") : document.querySelector("#call-panel .media-details");
  if (audioHome.insertBefore && audioBefore) audioHome.insertBefore($("human-audio"), audioBefore);
  placeStopControl();
  $("other-features").open = true;
  if (view === "history") { $("reception-history").open = true; refreshReceptionHistory({preserveDrafts: true}); }
  if (view === "settings") $("api-panel").open = true;
  for (const name of ["reception", "history", "settings"])
    $("nav-" + name).setAttribute("aria-current", name === view ? "page" : "false");
}
for (const name of ["reception", "history", "settings"])
  $("nav-" + name).onclick = () => showWorkspace(name);
$("activity-return").onclick = () => { showWorkspace("reception"); $("journey").scrollIntoView(); };
$("human-audio-retry").onclick = () => { $("human-audio").open = true; };
$("settings-pc-start").onclick = () => {
  if ($("settings-pc-start").disabled) return;
  showWorkspace("reception");
  $("beginner-start").click();
  $("journey").scrollIntoView();
};
$("recent-history").onclick = () => { showWorkspace("history"); $("reception-history").scrollIntoView(); };
$("journey-history").onclick = () => { showWorkspace("history"); $("reception-history").scrollIntoView(); };
$("beginner-acknowledge").onclick = () => {
  if ($("beginner-acknowledge").disabled) return;
  beginnerError = ""; setupFailure = false; renderJourney();
};
showWorkspace("reception");
function openDestination(link) {
  const target = document.querySelector(link.getAttribute("href"));
  for (let el = target; el; el = el.parentElement) if (el.tagName === "DETAILS") el.open = true;
}
for (const id of ["goal-phone", "goal-ai", "goal-try", "goal-reception", "api-details-link"])
  $(id).addEventListener("click", () => openDestination($(id)));
$("journey-link").addEventListener("click", event => {
  event.preventDefault();
  showWorkspace("reception");
  (document.body.dataset.callView === "true" && (document.body.dataset.workActive === "true" || document.body.dataset.callDetails === "true") ? $("call-panel") : $("journey")).scrollIntoView();
});
for (const link of document.querySelectorAll('a[href="#journey"]'))
  link.addEventListener("click", () => showWorkspace("reception"));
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
  callerFixedClosing = null;
  callerNode?.port.postMessage({type: "stop"}); callerNode?.disconnect(); callerNode = null;
  callerStream?.getTracks().forEach(track => track.stop()); callerStream = null;
  callerSource?.disconnect(); callerSource = null;
  const ws = callerAudio; callerAudio = null; ws?.close(); callerBinding = null;
  const old = callerContext; callerContext = null;
  if (old && old.state !== "closed") await old.close();
  $("caller-stop").disabled = true;
  $("caller-status").textContent = "発信者マイクを解除しました。接続・聴取の成否は別途確認してください。";
  renderJourney();
}
async function prepareCaller() {
  if (!browserCallerSelected || callerBinding || audio || !lastStatus?.external_caller?.available) return;
  const serial = ++callerSerial;
  const binding = callerBinding = {call_record_id: lastStatus.binding.call_record_id,
    connection_generation: lastStatus.binding.connection_generation};
  $("caller-microphone").disabled = true;
  renderJourney();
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
    let serverClock = null, browserClock = null, fixedClosing = null;
    const finishFixedClosing = (entry, state) => {
      if (fixedClosing !== entry) return;
      fixedClosing = null;
      if (callerFixedClosing === entry) callerFixedClosing = null;
      entry.cancelled = state !== "played";
      if (entry.source && state !== "played") {
        entry.source.onended = null;
        try { entry.source.stop(); } catch (_) {}
      }
      node.port.postMessage({type: "clear-playback"});
      node.port.postMessage({type: "gain", value: Number($("volume").value)});
      if (ws.readyState === WebSocket.OPEN)
        ws.send(JSON.stringify({type: "fixed-closing-result", token: entry.token, state}));
    };
    const beginFixedClosing = async token => {
      if (fixedClosing || typeof token !== "string" || !/^[0-9a-f]{32}$/.test(token)) {
        if (ws.readyState === WebSocket.OPEN && typeof token === "string")
          ws.send(JSON.stringify({type: "fixed-closing-result", token, state: "failed"}));
        return;
      }
      const entry = fixedClosing = callerFixedClosing = {token, source: null, gain: null, cancelled: false};
      node.port.postMessage({type: "gain", value: 0});
      node.port.postMessage({type: "clear-playback"});
      try {
        const reply = await fetch("/fixtures/reception-closing.wav", {cache: "no-store"});
        if (!reply.ok) throw new Error("fixed closing unavailable");
        const buffer = await ctx.decodeAudioData(await reply.arrayBuffer());
        if (fixedClosing !== entry || serial !== callerSerial) return;
        if (ctx.state !== "running" || !buffer.length) throw new Error("fixed closing unavailable");
        const source = entry.source = ctx.createBufferSource(), gain = entry.gain = ctx.createGain();
        source.buffer = buffer; gain.gain.value = Number($("volume").value);
        source.connect(gain); gain.connect(ctx.destination);
        source.onended = () => {
          if (fixedClosing !== entry || entry.cancelled) return;
          if (ctx.state !== "running") { finishFixedClosing(entry, "failed"); return; }
          // Drain microphone messages already captured by the worklet before
          // acknowledging graph completion. Keep old Live output muted.
          entry.rendered = true;
          node.port.postMessage({type: "capture-barrier", token: entry.token});
        };
        source.start();
        ws.send(JSON.stringify({type: "fixed-closing-result", token, state: "playing"}));
      } catch (_) {
        finishFixedClosing(entry, "failed");
      }
    };
    node.port.onmessage = ({data}) => {
      if (serial !== callerSerial || ws.readyState !== WebSocket.OPEN || serverClock === null) return;
      if (data.type === "played") { callerStats.playedFrames += data.frames; return; }
      if (data.type === "capture-barrier") {
        if (fixedClosing && fixedClosing.rendered && fixedClosing.token === data.token && ctx.state === "running")
          ws.send(JSON.stringify({type: "fixed-closing-result", token: data.token, state: "played"}));
        return;
      }
      if (data.type !== "input") return;
      if (fixedClosing && data.pcm && Array.from(data.pcm).filter(value => Math.abs(value) >= 1200).length >= 8)
        finishFixedClosing(fixedClosing, "interrupted");
      const age = ctx.currentTime - data.capturedAt;
      if (!Number.isFinite(age) || age < 0 || age > 0.15 || ws.bufferedAmount > 640) return;
      const packet = new Uint8Array(328), stamp = serverClock + (performance.now() - browserClock) / 1000 - age;
      new DataView(packet.buffer).setFloat64(0, stamp); packet.set(new Uint8Array(data.pcm.buffer), 8); ws.send(packet); callerStats.inputFrames++;
    };
    ws.onopen = () => { if (serial === callerSerial) ws.send(JSON.stringify({type: "external-pcm", clock: "browser-v1", ...binding, ...(personalBrowserAuthorized ? {personal_browser_capability: personalBrowserCapability} : {})})); else ws.close(); };
    ws.onmessage = ({data}) => {
      if (serial !== callerSerial) return;
      if (typeof data === "string") {
        let event; try { event = JSON.parse(data); } catch (_) { releaseCaller(); return; }
        if (event.type === "stopped") { releaseCaller(); return; }
        if (event.type === "fixed-closing" && serverClock !== null) { beginFixedClosing(event.token); return; }
        if (event.type === "fixed-closing-cancel" && serverClock !== null) {
          if (fixedClosing && fixedClosing.token === event.token) finishFixedClosing(fixedClosing, "interrupted");
          return;
        }
        if (event.type !== "ready" || event.rate !== 8000 || event.frame_samples !== 160 || !Number.isFinite(event.server_monotonic) || serverClock !== null) { releaseCaller(); return; }
        serverClock = event.server_monotonic; browserClock = performance.now();
        try { callerSource.connect(node); node.connect(ctx.destination); ws.send(JSON.stringify({type: "duplex-ready"})); }
        catch (_) { releaseCaller(); return; }
        $("caller-stop").disabled = false; $("caller-status").textContent = "発信者マイク接続中。実際の受聴は未確認です。"; renderJourney();
      } else {
        if (serverClock === null || data.byteLength !== 328) { releaseCaller(); return; }
        if (fixedClosing) return;
        const stamp = new DataView(data).getFloat64(0), age = serverClock + (performance.now() - browserClock) / 1000 - stamp;
        if (!Number.isFinite(age) || age < -0.05 || age > 0.25) return;
        const pcm = new Int16Array(data.slice(8)); node.port.postMessage({type: "audio", epoch: 0, pcm}, [pcm.buffer]); callerStats.outputFrames++;
      }
    };
    ws.onerror = () => { if (serial === callerSerial) { $("caller-status").textContent = "発信者音声の接続に失敗しました。"; beginnerError = "マイクの接続に失敗しました。会話を終了し、接続状態を確認してください。"; renderJourney(); } };
    ws.onclose = () => { if (callerAudio === ws) releaseCaller(); };
    acquired.getAudioTracks().forEach(track => track.addEventListener("ended", () => { if (serial === callerSerial) releaseCaller(); }, {once: true}));
  } catch (_) { if (serial === callerSerial) { await releaseCaller(); $("caller-status").textContent = "発信者マイクを準備できませんでした。"; beginnerError = "マイクを準備できませんでした。ブラウザの許可と接続を確認するか、中止してください。"; renderJourney(); } }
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
  if ($("stop").disabled || (lastStatus?.entrypoint === "incoming" && !incomingTargetStoppable(lastStatus))) return;
  // A separate control connection keeps stop reachable during a pending action.
  const stop = new WebSocket(`ws://${location.host}/control`);
  const binding = {...(lastStatus?.binding || {})};
  const incoming = lastStatus?.entrypoint === "incoming";
  stop.onopen = () => stop.send(JSON.stringify({action: "stop", ...binding}));
  stop.onmessage = ({data}) => { const e = JSON.parse(data); if (e.type === "result") { message(e.ok ? (incoming ? "安全停止を要求しました。実際の終了は別に確認してください。" : "試験停止を要求しました。端点の解放を待っています。") : e.error); stop.close(); } };
  stop.onerror = () => { error("停止要求を送信できませんでした"); stop.close(); };
};
$("example").onclick = () => send("reception", {scenario: "example"});
$("correction").onclick = () => send("reception", {scenario: "correction"});
$("private-proxy-input").oninput = () => render(lastStatus);
for (const [id, action] of [["private-proxy-send", "proxy-send"], ["private-proxy-stage", "proxy-stage"],
                            ["private-proxy-hold", "proxy-hold"], ["private-proxy-cancel", "proxy-cancel"]]) {
  $(id).onclick = () => {
    if ($(id).disabled || !privateProxyReady(lastStatus)) return;
    if (action === "proxy-send" && !$("private-proxy-input").value.trim() && !knownStagedProxy(lastStatus)) return;
    if (action === "proxy-send" && !proxyCostConfirmed()) {
      // The first send only shows the charge; the next press sends.
      if (!proxyCostConfirming) { proxyCostConfirming = true; render(lastStatus); return; }
      try { localStorage.setItem(proxyCostKey, "1"); } catch { /* asked again next time */ }
    }
    proxyCostConfirming = false;
    send(action, {revision: lastStatus?.private_proxy?.revision,
      ...(["proxy-send", "proxy-stage"].includes(action) ? {text: $("private-proxy-input").value} : {})});
  };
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
$("volume").oninput = () => { const value = Number($("volume").value); $("volume-value").textContent = Math.round(value * 100) + "%"; $("volume-note").textContent = value === 0 ? "0%：このブラウザの出力は無音です。送信媒体は停止しません。聴取は未確認です。" : "聴取は未確認。音量は控えめから。実ヘッドセット品質は未検証です。"; worklet?.port.postMessage({type: "gain", value}); listenNode?.port.postMessage({type: "gain", value}); if (callerFixedClosing) { if (callerFixedClosing.gain) callerFixedClosing.gain.gain.value = value; } else callerNode?.port.postMessage({type: "gain", value}); };

// The setup channel is separate from call control and never puts a key in a
// URL, localStorage, diagnostic object, status message or rendered markup.
let setupSocket, setupToken = null, setupPhase = "idle", setupBusy = false, setupTestBackend = false, setupKeyState = "unavailable", openaiKeyState = "unavailable", geminiKeyState = "unavailable", setupBudget = null, setupFailure = false, setupPjsipBinding = null, setupPreparationNonce = null, setupRunNonce = null, setupRearmedBinding = null, setupResult = null;
let dotsAudio = null, dotsCandidates = [], setupManaged = false, dotsActionError = "";
let shortTimingPrevious = {};
function restoreShortTiming() {
  for (const id of ["api-elapsed", "api-usage"]) {
    if (Object.hasOwn(shortTimingPrevious, id) && $(id).value === "120") $(id).value = shortTimingPrevious[id];
  }
  shortTimingPrevious = {};
}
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
const setupInputs = ["api-key", "api-model", "api-voice", "api-backend", "api-backend-model", "api-elapsed", "api-usage", "api-spec", "api-live-consent", "api-backend-consent", "api-private-proxy", "api-technical-short", "api-managed-stop", "api-source", "api-external-consent", "api-external-cost-confirmed", ...sipInputs];
let phoneAvailable = false;
let phoneWaiting = false;
let phoneLastSkip = null;
let phoneRouteCan = null;
let phoneHeadset = null, phoneHeadsetOutdated = null;
function phoneHeadsetText() {
  if (!phoneHeadset) return "";
  if (phoneHeadset.error === "headset-off-failed") return "ヘッドセットのハンズフリーを自動でOFFにできませんでした。通話音声がPCに回らない場合があります。";
  if (phoneHeadset.error === "headset-restore-failed") return "ヘッドセットのハンズフリーを元に戻せませんでした。デバイスマネージャーで確認してください。";
  if (phoneHeadset.active) return "待受中は " + phoneHeadset.devices.join("・") + " のハンズフリーをOFFにしています（通話用マイクは使えません。音楽は聞けます）。";
  return "";
}
// Phone call view from the live reception status (display only).
// The phone consent is given on the wizard's consent screen for one standby.
// Settings only reflect it; no other control turns the consent on.
let phoneCall = null, phoneLastCall = null, phoneWizardConsent = false;
const phoneCallActiveStates = ["waiting-incoming", "greeting", "mock-ai", "preparing", "human", "handoff-failed", "ending"];
function phoneCallLines(fragments) {
  const groups = [];
  for (const part of fragments || []) {
    const previous = groups.at(-1);
    if (previous && previous.speaker === part.speaker) previous.text += part.text;
    else groups.push({speaker: part.speaker, text: part.text});
  }
  return groups.slice(-8).map(group => (group.speaker === "caller" ? "相手：" : "AI：") + group.text.trim());
}
function trackPhoneCall(s) {
  if (!phoneNormal() || s?.entrypoint !== "incoming" || s.incoming_mode !== "live" || !s.binding?.call_record_id) return;
  const id = s.binding.call_record_id, active = phoneCallActiveStates.includes(s.state);
  if (!phoneCall || phoneCall.id !== id) {
    if (!active) return;
    phoneCall = {id, started: Date.now(), ended: null, state: s.state, lines: [], fields: {}};
  }
  if (phoneCall.ended) return;
  phoneCall.state = s.state;
  if (Array.isArray(s.transcript?.fragments)) phoneCall.lines = phoneCallLines(s.transcript.fragments);
  if (s.fields && typeof s.fields === "object") phoneCall.fields = s.fields;
  if (!active) { phoneCall.ended = Date.now(); phoneLastCall = phoneCall; }
}
function phoneCallText(call) {
  const fields = [["name", "名前"], ["purpose", "用件"], ["callback", "折り返し先"]]
    .map(([key, label]) => [label, call.fields?.[key]]).filter(([, v]) => typeof v === "string" && v && v !== "未取得")
    .map(([label, v]) => label + "：" + v);
  const lines = call.lines.length ? call.lines : ["（会話文字はまだありません）"];
  return [...(fields.length ? ["聞き取った内容", ...fields, ""] : []), "会話（最新8件）", ...lines].join("\n");
}
function phoneClock(ms) {
  const sec = Math.max(0, Math.floor(ms / 1000));
  return Math.floor(sec / 60) + ":" + String(sec % 60).padStart(2, "0");
}
let phoneLastMedia = null;
let phoneSessionError = null;
let phoneLastOutcome = null;
let phoneLastAudio = null;
let phoneHangup = null;
let phonePackage = "unconfirmed";
// Registering the phone worker through the Windows tray: "available",
// "requested" (the tray has not taken it yet), "opened", or null.
let phoneEnable = null;
const phoneNormal = () => $("api-source").value === "windows-phone" && !setupTestBackend;
// The line a standby receives: the fixed line (an IP extension of the Hikari
// Denwa router, the main use) or a smartphone over Bluetooth (a bonus). Both
// use the same standby, consent and timing; only the line differs. Earlier
// smartphone users keep the smartphone until they choose otherwise.
const receptionLineKey = "denwamate-reception-line-v1";
function storedLine() {
  try {
    const value = localStorage.getItem(receptionLineKey);
    if (value === "fixed" || value === "smartphone") return value;
    return localStorage.getItem("denwamate.setup-wizard-done.v1") === "1" ? "smartphone" : "fixed";
  } catch (_) { return "fixed"; }
}
let receptionLine = storedLine();
// Server projection of the fixed line: saved settings (never a password),
// standby status, the last registration check and whether it is active.
let fixedLine = null;
const fixedSelected = () => $("api-source").value === "windows-phone" && receptionLine === "fixed";
const lineReady = () => fixedSelected() ? !setupTestBackend && !!fixedLine?.settings : phoneAvailable;
const fixedOutcomes = {"person-answered": "本人が出ました（AIは出ていません）", "ended-at-answer": "出た直後に切れました（AIは出ていません）",
  "ai-answered": "AIが応対しました"};
function fixedCheckText(check) {
  if (!check) return "";
  return {checking: "ルーターに内線を登録できるか確かめています…",
    registered: `ルーターに内線を登録できました（${check.at}）。`,
    rejected: "ルーターが登録を断りました。ユーザIDとパスワード、ルーターの内線設定（有効・優先着信ポートが無効）を確認してください。",
    "no-response": "ルーターから返事がありません。ルーターのアドレスと、このPCが同じネットワークにつながっているかを確認してください。",
    error: "登録を確かめられませんでした。ルーターのアドレスとネットワークを確認してください。"}[check.state] || "";
}
// The PC's own network setting for the fixed line (Windows: WSL mirrored mode
// and the firewall rules, set through DenwaMate.exe). Empty when nothing is needed.
function fixedNetworkText() {
  const n = fixedLine?.network;
  if (!n || n.ready || n.platform === "linux") return "";
  const parts = n.platform === "wsl" ? [`WSLのミラーモード：${n.mirrored === true ? "設定済み" : n.mirrored === false ? "未設定" : "確認できません"}`,
    `ファイアウォールの許可：${n.firewall === true ? "設定済み" : n.firewall === false ? "未設定" : "確認できません"}`] : [];
  const how = n.request === "requested" ? "Windowsに出た「固定電話の通信を許可する」の画面で操作してください（ほかの窓の後ろに隠れていることがあります）。" :
    n.request === "available" ? "「このPCで固定電話の通信を許可する」を押すと、Windowsに確認の画面が出ます。内容を読み、よければ「はい」を選んでください。" :
    "タスクトレイ（画面右下）のDenwaMateのメニューで「固定電話の通信を許可する」を選んでください。";
  return "ネットワークの設定が必要です。" + (parts.length ? `（${parts.join("・")}）` : "") + how;
}
function fixedStatusText() {
  if (!fixedLine?.settings) return "固定電話の設定がまだありません。「受付」の「受付の準備へ」で、ルーターのアドレスと内線の情報を入れてください。";
  const s = fixedLine.status || {};
  if (["starting", "running", "stopping"].includes(setupPhase) && fixedLine.active) {
    let text = {starting: "待受を始めています。", registering: "ルーターに内線を登録しています。",
      registered: "着信待受中です（ルーターに内線を登録済み）。本人が出なければ、設定した秒数のあとAIが出ます。",
      retrying: "ルーターに登録できていません。自動で登録し直しています。",
      rejected: "ルーターが登録を断りました。ユーザIDとパスワードを確認してください。自動で登録し直します。",
      ringing: "着信中です。本人が出なければ、設定した秒数のあとAIが出ます。", call: "AIが応対しています。",
      restarting: "登録し直しています。", error: "ルーターに届きません。ネットワークを確認しています。"}[s.state] || "待受の状態を確認しています。";
    if (s.last && fixedOutcomes[s.last.outcome]) text += ` 直近の着信（${s.last.at}）：${fixedOutcomes[s.last.outcome]}。`;
    return text + (fixedNetworkText() ? " " + fixedNetworkText() : "");
  }
  const where = `ルーター ${fixedLine.settings.hgw} の内線${fixedLine.settings.extension}で受けます。`;
  return where + (fixedCheckText(fixedLine.check) || "待受を始めると、ルーターに内線を登録します。");
}

function phoneFailureView(result) {
  const f = result?.phone_failure;
  const apis = {1: "登録の照合・接続", 2: "対象回線の取得", 3: "着信一覧の判定",
    4: "着信方向の確定", 5: "同じ着信の保持", 6: "未応答の受話判断", 7: "同じ呼の状態照合",
    8: "音声転送可否", 9: "AcceptIncomingAsync", 10: "受話直前の保持呼照合",
    11: "GetAllActivePhoneCallsAsync の呼出し", 12: "OperationStatus", 13: "AllActivePhoneCalls / Size / GetAt",
    14: "GetPhoneCallInfo", 15: "PhoneCallInfo.LineId", 16: "PhoneCall.Status", 17: "PhoneCall.CallId",
    18: "PhoneCallInfo.CallDirection", 19: "AllActivePhoneCalls", 20: "一覧の Size", 21: "一覧の GetAt",
    22: "GetAllActivePhoneCallsAsync の完了取得"};
  const conditions = {1: "Windowsが一覧取得の成功を返しませんでした", 2: "一覧に呼の実体がありません",
    3: "対象と異なる回線の呼を検出しました", 4: "終了していない呼を複数検出しました",
    5: "呼の識別子を取得できませんでした", 6: "すでに対象外とした呼を再検出しました",
    7: "呼の状態が着信中ではありませんでした", 8: "呼の方向が着信ではありませんでした",
    9: "呼の一覧を取得できませんでした"};
  const states = {0: "Lost（状態喪失）", 1: "Incoming（着信中）", 2: "Dialing（発信中）",
    3: "Talking（通話中）", 4: "Held（保留中）", 5: "Ended（終了）"};
  const directions = {0: "Unknown（不明）", 1: "Incoming（着信）", 2: "Outgoing（発信）"};
  let reason = "停止原因を特定できる情報がありません。";
  const lines = [];
  if (f && Object.hasOwn(apis, f.stage)) {
    lines.push("処理：" + apis[f.stage]);
    if (f.kind === "condition_rejected" && Object.hasOwn(conditions, f.condition)) {
      reason = conditions[f.condition] + "。";
      lines.push("分類：取得結果による停止（Windows例外ではありません）");
    } else if (f.kind === "winrt_exception" || (!f.version && /^0x[0-9A-F]{8}$/.test(f.hresult || ""))) {
      reason = apis[f.stage] + "でWindowsがエラーを返しました。";
      lines.push("分類：Windows API例外");
    } else if (f.kind === "unknown_exception") {
      reason = apis[f.stage] + "で種類不明の例外が発生しました。";
      lines.push("分類：不明な例外（HRESULTなし）");
    } else {
      reason = "停止した処理は記録されていますが、停止条件・実際の値は未記録です。";
      lines.push("分類：未特定。処理名だけでAPI失敗とは断定できません。");
    }
    if (/^0x[0-9A-F]{8}$/.test(f.hresult || "")) lines.push("HRESULT：" + f.hresult);
    for (const [key, label, names] of [["call_status", "最後に取得した呼状態", states],
      ["direction", "取得した方向", directions], ["row_count", "一覧の全行数", {}],
      ["nonended_seen", "停止までに確認した未終了の呼数", {}], ["operation_status", "Windows操作結果値", {}]]) {
      if (Number.isInteger(f[key])) lines.push(`${label}：${Object.hasOwn(names, f[key]) ? names[f[key]] : f[key]}`);
    }
  }
  if (result?.connection_attempts === 0) lines.push("AI接続：0回（AI接続前に停止）");
  lines.push(result?.phone_cleanup_confirmed === true ? "受付処理の停止：確認済み" : "通話の終了・後片付け：未確認");
  return {reason, detail: lines.join("\n")};
}
function phoneSkipText() {
  const k = phoneLastSkip;
  if (!k) return "";
  const routes = {1: "音声をPCへ回せる（Can）", 2: "音声をPCへ回せない（Cannot）", 3: "判定不明（Unknown）", 4: "判定不能（Unsafe）"};
  const seens = {1: "着信中", 2: "通話中（本人が応答）", 3: "終了", 4: "別の呼・状態変化", 5: "状態不明"};
  const reasons = {"route-unavailable": "PCへ音声を回せないと判定したため応答しませんでした",
    "user-or-end": "応答前に本人の応答または着信終了を検出したため応答しませんでした",
    "other": "応答条件がそろわなかったため応答しませんでした"};
  return `直前の着信（${k.at || "時刻不明"}）：${reasons[k.reason] || "応答しませんでした"}。\n音声経路：${routes[k.route] || "未判定"}\n最後の呼状態：${seens[k.seen] || "未取得"}`;
}
function phoneMediaText() {
  const m = phoneLastMedia;
  if (!m) return "";
  const steps = {30: "通話中への移行待ち", 31: "通話中にならなかった", 32: "音声経路の確認", 33: "音声経路が想定外",
    34: "PCへ音声を回せるかの確認", 35: "通話中の再確認", 36: "音声経路のPC切替要求", 37: "PC切替の完了待ち", 38: "音声デバイスの接続"};
  const seens = {1: "着信中", 2: "通話中", 3: "終了", 4: "別の呼・状態変化", 5: "状態不明"};
  const audios = {1: "不明（Unknown）", 2: "PC側（Local）", 3: "スマホ側（Remote）"};
  const lines = ["受話後、音声をPCへつなぐ前に停止しました。", "停止箇所：" + (steps[m.stage] || "番号 " + m.stage)];
  if (m.hresult) lines.push("Windowsエラー：" + m.hresult);
  if (Number.isInteger(m.seen)) lines.push("呼の状態：" + (seens[m.seen] || m.seen));
  if (Number.isInteger(m.audio)) lines.push("音声経路：" + (audios[m.audio] || m.audio));
  if (m.media_status && m.media_status !== "not-started") lines.push("音声デバイス：" + m.media_step + " / " + m.media_status + (m.media_error ? " (" + m.media_error + ")" : ""));
  return lines.join("\n");
}
function phoneTraceLabel(name) {
  const labels = {admitted: "着信の受付", bound: "通話の特定", "peer-attached": "音声の接続", "output-ready": "AIの声の準備",
    closed: "終了", "hang-up-requested": "電話を切る要求", failed: "失敗"};
  return Object.hasOwn(labels, name) ? labels[name] : "その他の処理";
}
// The phones Windows has paired are not exactly one: counted by the server after
// a worker that ended before it could register for or answer any call.
function phonePairingView() {
  const count = setupPhase === "finished" ? setupResult?.phone_candidates : null;
  if (!Number.isInteger(count) || count === 1) return null;
  const detail = "待受を始める前に止まりました。電話には出ていません。AIにもつないでいません。";
  const brief = "「受付」の画面で、つなぎ直す手順を確認してください。";
  return count === 0 ? {title: "スマホがこのPCとペアリングされていません", warning: true, detail, brief,
    next: "Windowsの「設定」→「Bluetoothとデバイス」で、次の順につなぎ直してください。\n" +
      "1. Bluetoothがオンか確かめる（オフならオンにして、スマホが一覧にあれば4へ）\n" +
      "2. スマホのBluetooth設定で、このPCの古い登録を削除する\n" +
      "3. PCで「デバイスの追加」→「Bluetooth」からスマホを選び、両方に出た番号が同じか確かめて許可する\n" +
      "4. スマホのBluetooth設定で、このPCの「通話」をオンにする\n" +
      "終わったら「準備の画面に戻る」を押して、もう一度待受を始めてください。"} :
    {title: "電話に使えるスマホが" + count + "台つながっています", warning: true, detail, brief,
      next: "DenwaMateで受けられるスマホは1台です。Windowsの「設定」→「Bluetoothとデバイス」で、使わないスマホの「デバイスの削除」を選び、1台にしてください。\n" +
        "終わったら「準備の画面に戻る」を押して、もう一度待受を始めてください。"};
}
function phoneStatusView() {
  const failed = setupPhase === "finished" && setupResult?.phone_start_failed === true;
  if (!phoneNormal() && !failed) return null;
  const pairing = phonePairingView();
  if (pairing) return pairing;
  if (failed) {
    const failure = phoneFailureView(setupResult);
    return {title: "スマホ受付が停止しました", next: "電話はかけ直さず、「詳しく見る」で内容を確認してください。",
      detail: failure.reason + "\n" + failure.detail, warning: true};
  }
  if (!setupToken) return {title: "DenwaMateとの接続が切れています", next: "DenwaMateを起動し、この画面を開き直してください。通話の終了は未確認です。", warning: true};
  // A failed reception leaves the call up: say so before anything else.
  const leftCall = ["left-connected", "state-unknown"].includes(phoneHangup?.result);
  const leftTitle = phoneHangup?.result === "left-connected" ? "通話がつながったままです" : "通話がつながったままの可能性があります";
  if (leftCall && setupPhase !== "finished") return {title: leftTitle, next: phoneHangupText(phoneHangup.result)[1], warning: true};
  const fixedCall = fixedSelected() ? fixedLine?.call : null;
  if (fixedSelected() && fixedLine?.active && fixedLine?.status?.state === "handset")
    return {title: "受話器で通話中です", next: "家の電話機で話しています。AIと文字起こしは止めています。電話を切ると待受に戻ります。"};
  if (fixedSelected() && fixedLine?.active && fixedLine?.status?.state === "hold")
    return {title: "AIが止まりました（電話はつながったままです）",
      next: "相手が切るまで電話はそのままです。" + (fixedCall?.available ? "「受話器に回す」で家の電話機に回せます。" : "") +
        "終えるときは「電話を切る」を押してください。", warning: true};
  if (fixedSelected() && fixedCall?.state === "calling")
    return {title: "受話器を呼び出しています", next: "家の電話機が出るまでAIが応対を続けます。やめるときは「呼び出しを取り消す」を押してください。", call: true};
  // The waiting fixed-line console is not a call: only "call" shows the call view below.
  if (fixedSelected() && ["starting", "running"].includes(setupPhase) && fixedLine?.active && fixedLine?.status?.state !== "call") {
    const state = fixedLine?.status?.state;
    const titles = {registered: "固定電話の着信を待っています", ringing: "着信中です（本人が出なければAIが出ます）",
      call: "通話を受けました（AIを接続中）", registering: "ルーターに内線を登録しています",
      restarting: "ルーターに登録し直しています", retrying: "ルーターに登録できていません",
      rejected: "ルーターが登録を断りました", error: "ルーターに届きません"};
    const warning = ["retrying", "rejected", "error"].includes(state);
    return {title: titles[state] || "固定電話の待受を準備しています",
      next: (warning ? fixedStatusText() + " " : "先に自分で出た電話には、AIは出ません。") + "やめるときは「待受を止める」を押してください。",
      warning};
  }
  if (setupFailure && setupPhase === "idle") return {title: "設定確認に失敗しました", next: "待受は始まっていません。「詳しく見る」で内容を確認してください。", detail: $("api-status").textContent, warning: true};
  if (["starting", "running"].includes(setupPhase) && phoneCall && !phoneCall.ended && !phoneWaiting)
    return {title: phoneCall.state === "waiting-incoming" ? "通話を受けました（AIを接続中）" : "通話中（AIが応対しています）",
      next: "経過 " + phoneClock(Date.now() - phoneCall.started) + "　相手の発言とAIの応答は下に文字で表示されます。",
      detail: phoneCallText(phoneCall), call: true};
  const previousCall = phoneLastCall ? "直前の通話（" + new Date(phoneLastCall.started).toLocaleTimeString("ja-JP", {hour: "2-digit", minute: "2-digit"}) +
    "・" + phoneClock(phoneLastCall.ended - phoneLastCall.started) + "）\n" + phoneCallText(phoneLastCall) +
    (phoneAudioText(phoneLastAudio) ? "\n\n" + phoneAudioText(phoneLastAudio) : "") : "";
  if (setupPhase === "starting" && phoneWaiting && phoneRouteCan === false) return {title: "待受中（音声がつながらない可能性があります）",
    next: "Windowsが、スマホの通話の音声をこのPCへ回せないと判定しています。ほかのBluetoothヘッドセットのハンズフリー接続を切ってください。状態が変わると、この表示は自動で変わります。" + phoneHeadsetText(),
    detail: [phoneSkipText(), previousCall].filter(Boolean).join("\n\n"), warning: true};
  if (setupPhase === "starting" && phoneWaiting) return {title: phoneRouteCan === true ? "スマホの着信を待っています（AI応答可能）" : "スマホの着信を待っています", next: "先に自分で出た通話には、AIは出ません。やめるときは「待受を止める」を押してください。" + phoneHeadsetText(),
    detail: [phoneSkipText(), previousCall].filter(Boolean).join("\n\n"), warning: !!phoneLastSkip || !!phoneHeadset?.error, open: !!previousCall};
  if (setupPhase === "starting") return {title: "スマホ受付を準備しています", next: "待受表示に変わるまで発信せずお待ちください。", detail: phoneSkipText(), warning: !!phoneLastSkip};
  if (setupPhase === "running") return {title: "スマホ受付を処理しています", next: "この画面で応対と終了の状態を確認できます。"};
  if (setupPhase === "stopping") return {title: "停止を確認しています", next: "停止要求を送信しました。まだ停止完了ではありません。"};
  const hangup = phoneHangup ? phoneHangupText(phoneHangup.result) : null;
  // A call that ended and was saved to the history is an ordinary end even when
  // this PC could not confirm every cleanup step; those stay in the details.
  const endedSaved = !hangup && setupResult?.finalization === "unconfirmed" && setupResult?.history_saved === true &&
    setupResult?.channel_end_confirmed === true && setupResult?.phone_call_ended === true;
  if (setupPhase === "finished") return {title: hangup ? leftCall ? leftTitle : "AI受付がエラーで止まりました" : endedSaved ? "通話は終了しました" :
      setupResult?.finalization === "unconfirmed" ? "終了状態を確認できません" : "受付処理が終了しました",
    next: (hangup ? hangup[1] + (phoneHangup.recorded ? "" : "受付履歴への記録は未確認です。") + " " : "") +
      (endedSaved ? "受付内容は受付履歴に保存しました。" : "") +
      "「準備の画面に戻る」を押すと、もう一度待受を始められます。", detail: [endedSaved ?
      "Windowsは通話の終了を確認しています。\n確認できなかったこと：このPCでの後片付け（通話workerの終了処理）を最後まで確認できませんでした。スマホ側の通話の終了（携帯電話網）と、スマホへ音声が戻ったかは確認していません。" : "",
      phoneAudioText(phoneLastAudio), liveErrorText(setupResult?.media_diagnostic), phoneLastOutcome ? "通話音声の処理終了：" + phoneLastOutcome.media_step + " / " + phoneLastOutcome.media_status +
      (phoneLastOutcome.media_error ? "（エラー " + phoneLastOutcome.media_error + "）" : "") +
      "\n経過 " + (phoneLastOutcome.elapsed_ms / 1000).toFixed(1) + "秒・受信ブロック " + phoneLastOutcome.reads +
      "・送信ブロック " + phoneLastOutcome.writes + "・受信サンプル " + phoneLastOutcome.samples : "", phoneSessionError ? "受付処理（PC側）のエラー：" + phoneSessionError.type + " " + (phoneSessionError.message || "") + (phoneSessionError.where ? "（" + phoneSessionError.where + "）" : "") +
      (phoneSessionError.during ? "\n先に起きたエラー：" + phoneSessionError.during.type + " " + (phoneSessionError.during.message || "") + (phoneSessionError.during.where ? "（" + phoneSessionError.during.where + "）" : "") : "") +
      (phoneSessionError.trace ? "\n経過（秒）：" + Object.entries(phoneSessionError.trace).map(([k, v]) => phoneTraceLabel(k) + " " + v).join(" / ") : "") +
      (phoneSessionError.input ? "\nPC側で受けた相手音声（20msフレーム）：受信 " + phoneSessionError.input.received + "・転送 " + phoneSessionError.input.sent +
        "・遅延で破棄 " + phoneSessionError.input.stale + "・時刻不整合 " + (phoneSessionError.input.future + phoneSessionError.input.early) + "・重複 " + phoneSessionError.input.repeat : "") : "", phoneMediaText(), $("api-status").textContent].filter(Boolean).join("\n\n"), warning: !!hangup || (setupResult?.finalization === "unconfirmed" && !endedSaved)};
  if (setupBusy) return {title: "設定を確認しています", next: "完了までお待ちください。まだ待受は開始していません。"};
  if (setupPhase === "prepared") return {title: $("api-start").disabled ? "待受を開始できません" : "待受を始める準備中です",
    next: $("api-start").disabled ? "「接続を中止する」を押して、もう一度やり直してください。" : "そのままお待ちください。",
    detail: $("api-start").disabled ? $("api-start-reason").textContent : ""};
  return {title: "待受はまだ開始していません", next: "「受付」の画面で、順番に準備してください。"};
}
function renderFixedCall() {
  const call = fixedSelected() && fixedLine?.active ? fixedLine.call : null;
  const state = fixedLine?.status?.state;
  const inCall = !!call && (["call", "hold"].includes(state) || call.state === "calling");
  $("fixed-call-actions").hidden = !inCall;
  if (!inCall) return;
  const busyLeg = ["calling", "connecting", "connected"].includes(call.state);
  $("fixed-handset").hidden = !call.available || busyLeg || state === "handset";
  $("fixed-handset-cancel").hidden = call.state !== "calling";
  $("fixed-hangup").hidden = !call.hold || call.state === "connected";
  for (const id of ["fixed-handset", "fixed-handset-cancel", "fixed-hangup"]) $(id).disabled = setupBusy || !setupToken;
}
for (const [id, action] of [["fixed-handset", "fixed-handset"], ["fixed-handset-cancel", "fixed-handset-cancel"], ["fixed-hangup", "fixed-hangup"]])
  $(id).onclick = () => { if (!$(id).disabled && setupSend(action)) $(id).disabled = true; };
// The headset registered for the standby switch was paired again: Windows has
// it as another device. The tray renews the registration after its own yes and
// administrator approval.
function headsetOutdatedText(state) {
  const how = {available: "「ヘッドホンを登録し直す」を押すと、Windowsに確認の画面が出ます。「はい」を選び、続けて出る管理者の確認を許可してください。",
    requested: "Windowsに出た「スマホ受付を有効にする」の画面で操作してください（ほかの窓の後ろに隠れていることがあります）。",
    standby: "待受を止めると、この画面から登録し直せます。",
    menu: "タスクトレイ（画面右下）のDenwaMateのメニューで「スマホ受付を有効にする」を選ぶと、登録し直せます。"};
  return Object.hasOwn(how, state) ? "ヘッドホンの登録が古くなっています。このままでは、待受中にハンズフリーを自動でOFFにできず、通話の音声がこのPCに届かないことがあります。" + how[state] : "";
}
function renderHeadsetOutdated() {
  const text = receptionLine === "smartphone" ? headsetOutdatedText(phoneHeadsetOutdated) : "";
  $("headset-outdated").hidden = !text;
  $("headset-outdated-text").textContent = text;
  $("headset-renew").hidden = phoneHeadsetOutdated !== "available";
  $("headset-renew").disabled = setupBusy || !setupToken;
}
$("headset-renew").onclick = () => { if (!$("headset-renew").disabled && setupSend("enable-phone-reception")) $("headset-renew").disabled = true; };
function renderPhoneStatus() {
  renderHeadsetOutdated();
  renderFixedCall();
  const view = phoneStatusView();
  $("phone-state-card").hidden = !view;
  if (!view) return;
  $("phone-state-title").textContent = view.title;
  $("phone-state-next").textContent = view.next;
  $("phone-state-detail").textContent = view.detail || "";
  $("phone-state-details").hidden = !view.detail;
  $("phone-state-details").open = !!view.detail && !!view.open;
  $("phone-state-details").querySelector("summary").textContent = view.call || view.open ? "通話の内容" : "詳しく見る";
  $("phone-state-card").dataset.warning = String(!!view.warning);
}

const phoneTimingKey = "denwamate.normal-phone-timing.v1";
const phoneAnswerKey = "denwamate.phone-answer-wait.v1";
const validAnswerWait = value => Number.isInteger(value) && value >= 1 && value <= 60;
const answerWait = () => $("phone-answer-wait").validity.badInput ? NaN : Number($("phone-answer-wait").value);
try {
  const saved = localStorage.getItem(phoneAnswerKey);
  if (saved !== null && validAnswerWait(Number(saved))) $("phone-answer-wait").value = saved;
} catch (_) { /* The visible default remains usable without browser storage. */ }
const phoneMaxSeconds = 4294952.295; // Native DWORD milliseconds, less the retirement reserve.
const validPhoneSeconds = value => Number.isFinite(value) && value >= 0 && value <= phoneMaxSeconds;
const phoneSeconds = id => $(id).validity.badInput ? NaN : Number($(id).value);
function phoneLimitText(id) {
  const seconds = phoneSeconds(id);
  return !validPhoneSeconds(seconds) ? "入力を確認" : seconds === 0 ? "上限なし" : `${seconds}秒`;
}
function restorePhoneTiming() {
  try {
    const raw = localStorage.getItem(phoneTimingKey);
    if (raw === null) {
      $("phone-timing-feedback").textContent = "保存された時間設定はありません。";
      return;
    }
    const data = JSON.parse(raw);
    if (!data || typeof data !== "object" || Array.isArray(data) ||
        Object.keys(data).sort().join(",") !== "elapsed,usage,version" || data.version !== 1 ||
        !validPhoneSeconds(data.elapsed) || !validPhoneSeconds(data.usage)) throw new Error("invalid saved timing");
    $("phone-elapsed").value = data.elapsed === 0 ? "" : String(data.elapsed);
    $("phone-usage").value = data.usage === 0 ? "" : String(data.usage);
    $("phone-timing-details").open = false;
    $("phone-timing-feedback").textContent = "このブラウザに保存した時間を表示しています。同意は毎回必要です。";
  } catch (_) {
    $("phone-timing-feedback").textContent = "保存した時間を読み取れません。前の制限は復元されていないので、同意する前に今回の設定を確認してください。";
  }
}
function clearPhoneConsent() {
  if (phoneNormal() && setupPhase === "idle") { phoneWizardConsent = false; $("phone-audio").checked = $("phone-cost").checked = false; }
}
restorePhoneTiming();
$("phone-answer-wait").addEventListener("input", () => {
  clearPhoneConsent();
  $("phone-answer-feedback").textContent = "変更は未保存です。";
  setupRender({phase: setupPhase});
});
$("phone-answer-save").onclick = () => {
  if (!phoneNormal() || setupPhase !== "idle" || setupBusy || !lineReady()) return;
  const value = answerWait();
  if (!validAnswerWait(value)) { $("phone-answer-feedback").textContent = "1〜60の整数を入力してください。"; return; }
  try {
    localStorage.setItem(phoneAnswerKey, String(value));
    $("phone-answer-feedback").textContent = `${value}秒をこのブラウザに保存しました。`;
  } catch (_) { $("phone-answer-feedback").textContent = "保存できませんでした。今回の設定は使えます。"; }
};
// Normal phone reception: the two consent boxes are not shown. They follow the
// consent given on the wizard's consent screen for this standby, and "use
// saved key" is the owner default.
// AI provider for phone reception and the ordinary PC conversation. Older
// experiment routes keep OpenAI. Each provider has its own saved key.
const providerKey = "denwamate-ai-provider-v1";
const geminiPaidKey = "denwamate-gemini-paid-v1";
const providerDefaults = {
  openai: {model: "gpt-live-1.1", voice: "harema", backendModel: "gpt-6-luna",
           text: "音声会話：gpt-live-1.1 / harema、受付処理：gpt-6-luna（出力上限1024）。",
           send: "マイク音声はOpenAIのLiveへ、受付処理に必要な会話文字はResponsesへ送信します。マイク許可は開始後に求めます。"},
  gemini: {model: "gemini-3.8-live", voice: "Kore", backendModel: null,
           text: "音声会話：gemini-3.8-live / Kore、受付処理：同じGeminiモデル。",
           send: "マイク音声と受付処理に必要な会話は、GoogleのGemini Liveへ送信します。マイク許可は開始後に求めます。"}};
function selectedProvider() { return $("api-provider").value === "gemini" ? "gemini" : "openai"; }
function storedProvider() { try { return localStorage.getItem(providerKey) === "gemini" ? "gemini" : "openai"; } catch (_) { return "openai"; } }
function syncProviderKeyState() { setupKeyState = selectedProvider() === "gemini" ? geminiKeyState : openaiKeyState; }
// The dropdown's onchange already shows the new provider, so compare with
// the last applied one, not the current selection.
let appliedProvider = selectedProvider();
function applyProvider(provider, persist = true) {
  provider = provider === "gemini" ? "gemini" : "openai";
  const d = providerDefaults[provider];
  if (provider !== selectedProvider() || provider === "gemini") {
    $("api-private-proxy").checked = false;
  }
  $("api-provider").value = provider;
  $("api-model").value = d.model; $("api-voice").value = d.voice; $("api-backend").value = "responses";
  $("api-backend-model").value = d.backendModel || d.model;
  $("api-backend-model").readOnly = provider === "gemini";
  $("customer-model-voice").textContent = d.text;
  $("beginner-send-note").textContent = d.send;
  $("gemini-paid-label").hidden = provider !== "gemini";
  // Clear only on a real switch: a key typed for this provider must reach
  // the start request instead of silently falling back to the saved key.
  if (provider !== appliedProvider) $("api-key").value = "";
  appliedProvider = provider;
  syncProviderKeyState();
  if (persist) { try { localStorage.setItem(providerKey, provider); } catch (_) {} }
}
$("api-provider").onchange = () => { applyProvider($("api-provider").value); wizard = null; setupRender({phase: setupPhase}); };
$("gemini-paid").onchange = () => {
  try { localStorage.setItem(geminiPaidKey, $("gemini-paid").checked ? "1" : "0"); } catch (_) {}
  setupRender({phase: setupPhase});
};
$("api-model").addEventListener("input", () => {
  if (selectedProvider() === "gemini") $("api-backend-model").value = $("api-model").value.trim();
});
try { $("gemini-paid").checked = localStorage.getItem(geminiPaidKey) === "1"; } catch (_) {}
if (storedProvider() === "gemini") applyProvider("gemini", false);
function applyPhoneDefaults() {
  const normal = phoneNormal();
  if (normal) {
    $("phone-audio").checked = $("phone-cost").checked = phoneWizardConsent;
    if (setupKeyState === "saved" && !$("api-key").value.trim()) $("api-use-saved").checked = true;
  }
  for (const id of ["phone-audio", "phone-cost"]) $(id).closest("label").style.display = normal ? "none" : "";
  $("api-use-saved").closest("label").style.display = normal && setupKeyState === "saved" ? "none" : "";
}
function missingSetup() {
  applyPhoneDefaults();
  const missing = [];
  if ($("api-source").value === "windows-phone") {
    if (!lineReady()) missing.push(fixedSelected() ? "固定電話（ひかり電話のルーター）の設定" : "使用可能なWindowsスマホ受付接続");
    if (phoneNormal() && !validAnswerWait(answerWait())) missing.push("応答までの秒数（1〜60の整数）");
    if (!$("phone-audio").checked || !$("phone-cost").checked) missing.push("スマホ通話専用の音声・料金の同意");
    if (selectedProvider() === "gemini" && !$("gemini-paid").checked) missing.push("Geminiキーが有料枠であることの確認");
  }
  if (!$("api-key").value.trim() && !($("api-use-saved").checked && setupKeyState === "saved")) missing.push("利用キー");
  if (!$("api-model").value.trim()) missing.push("AIモデル");
  if (!$("api-voice").value.trim()) missing.push("音声");
  if (!$("api-backend").value) missing.push("受付backendの選択");
  if ($("api-backend").value === "responses" && !$("api-backend-model").value.trim()) missing.push("Responsesモデル");
  if (!phoneNormal() && $("api-private-proxy").checked && ($("api-backend").value !== "responses" || $("api-backend-model").value.trim() !== "gpt-6-luna")) missing.push("私的指示用のgpt-6-luna");
  if (!phoneNormal() && $("api-technical-short").checked && ($("api-source").value !== "browser-pcm" || !$("api-private-proxy").checked || Number($("api-elapsed").value) !== 120 || Number($("api-usage").value) !== 120)) missing.push("短い試験のブラウザ発信者・私的指示・120秒設定");
  if (!phoneNormal() && $("api-managed-stop").checked && !$("api-technical-short").checked) missing.push("観測停止に対応した短い試験設定");
  const normalBrowser = $("api-mode").value === "live" && $("api-source").value === "browser-pcm" &&
    !setupTestBackend && setupBudget?.mode !== "external-self-confirmation";
  if (normalBrowser && (Number($("api-elapsed").value) !== 0 || Number($("api-usage").value) !== 0))
    missing.push("通常通話は試験用の時間上限を使いません");
  if ($("api-mode").value === "live" && $("api-source").value === "browser-pcm" && !setupTestBackend &&
      setupBudget?.mode === "external-self-confirmation" &&
      (Number($("api-elapsed").value) !== 300 || Number($("api-usage").value) !== 420))
    missing.push("単回試験に必要な経過300秒・usage420秒");
  for (const id of phoneNormal() ? ["phone-elapsed", "phone-usage"] : ["api-elapsed", "api-usage"]) {
    const value = Number($(id).value);
    if (phoneNormal()) {
      if (!validPhoneSeconds(phoneSeconds(id))) missing.push("スマホ受付の時間設定（上限を指定するときは最大4294952.295秒）");
      continue;
    }
    if (!Number.isFinite(value) || (normalBrowser ? value !== 0 : value <= 0 || value > 420))
      missing.push(normalBrowser ? "通常通話の時間設定" : id === "api-elapsed" ? "停止までの経過時間（420秒以内）" : "usage停止時間（420秒以内）");
  }
  if (!phoneNormal()) {
    if (!$("api-spec").checked) missing.push("試験条件の確認");
    if (!$("api-live-consent").checked) missing.push("Live利用の確認");
    if ($("api-backend").value === "responses" && !$("api-backend-consent").checked) missing.push("Responses利用の確認");
  }
  if ($("api-source").value === "browser-pcm" && !setupTestBackend && !$("api-external-cost-confirmed").checked) missing.push("費用の外部本人確認");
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
  if (typeof status.phone_release === "string") {
    const release = status.phone_release;
    const descriptions = {
      available: "12月1日14:50の受付について、Windowsの確認画面を開きます。対象を確認して「解除する」を選ぶまで登録は変更されません。",
      confirming: "Windows側で対象と現在の条件を確認しています。中止するにはWindowsでキャンセルするか、この画面を閉じてください。",
      cancelled: "キャンセルしました。登録は変更していません。",
      refused: "対象・所有・無通話などの条件を確認できませんでした。登録は変更していません。",
      unconfirmed: "解除の完了は確認できません。自動で再試行しません。",
      empty: "今回の操作で登録解除と空の状態を確認しました。待受は開始していません。"
    };
    const checks = {
      handshake: "解除処理との開始通信",
      "owner-binding": "所有履歴の照合情報の受信",
      "refused-binding": "拒否履歴の照合情報の受信",
      directory: "保護記録フォルダーの取得と所有確認",
      "fixed-lock": "固定記録の読取・排他・所有確認",
      history: "保護記録の構成照合",
      peer: "ほかの受付処理が動いていないことの確認",
      "record-open": "履歴・日誌の読取・排他・所有確認",
      "record-owner": "履歴の所有者とアクセス権の照合",
      journal: "所有日誌の読取と内容照合",
      "record-binding": "アプリと保護履歴の照合",
      current: "通信相手・期限・記録フォルダーの継続確認",
      target: "対象のスマホの列挙と照合",
      transport: "対象の電話接続情報の取得と照合",
      registered: "Windowsのアプリ登録確認",
      registration: "現在の登録の所有照合",
      line: "現在の電話回線の取得",
      "calls-check": "現在の呼一覧と対象・所有の確認",
      "calls-present": "現在の呼一覧が空であることの確認",
      "calls-not-ended": "すべての呼の対象回線一致・終了状態の確認",
      confirmation: "Windowsの最終確認画面",
      recheck: "最終確認後の条件再照合",
      retention: "変更前の記録確定通信",
      receipt: "Windows側の変更前記録の作成",
      "final-recheck": "変更直前の条件再照合",
      unregister: "Windowsの登録解除",
      "release-check": "登録解除後の空状態確認と記録",
      "recheck-line": "最終確認後の現在回線の取得・照合",
      "recheck-calls": "最終確認後の無呼条件の再照合",
      records: "製品側の保護記録の照合・確定",
      launch: "解除処理の起動",
      entry: "Windows側の解除処理の起動条件",
      relay: "Windows中継処理の起動・通信・終了確認",
      protocol: "解除処理との結果通信",
      result: "解除処理の終了結果",
      save: "解除結果の保存",
      legacy: "旧版の一括条件確認"
    };
    const reason = typeof status.phone_reason === "string" && status.phone_reason.startsWith("release-")
      ? status.phone_reason.slice(8) : "";
    const operation = reason.endsWith("-operation");
    const check = checks[operation ? reason.slice(0, -10) : reason];
    const detail = ["refused", "unconfirmed"].includes(release) && check
      ? ` 確認できなかった${operation ? "操作" : "項目"}：${check}。` : "";
    const savedError = status.phone_release_error;
    const errorOperation = typeof savedError?.operation === "string" &&
      /^release-[a-z-]+-operation$/.test(savedError.operation)
      ? checks[savedError.operation.slice(8, -10)] : null;
    const errorDetail = ["refused", "unconfirmed"].includes(release) && errorOperation &&
      typeof savedError.hresult === "string" && /^0x[0-9A-F]{8}$/.test(savedError.hresult)
      ? ` 解除例外：${errorOperation}／HRESULT ${savedError.hresult}（${savedError.saved === true ? "保存済み" : "保存未確認"}）。` : "";
    $("phone-release-panel").hidden = !Object.hasOwn(descriptions, release);
    $("phone-release-status").textContent = status.action === "confirm-phone-release" && !ok
      ? "現在は確認画面を開けません。他の受付や準備がない状態で確認してください。" : (descriptions[release] || "") + detail + errorDetail;
    $("phone-release").disabled = !setupToken || setupBusy || status.phone_release_available !== true;
  }
  if (!setupToken) $("phone-release").disabled = true;
  const previousPhase = setupPhase;
  const previousBrowserCallerSelected = browserCallerSelected;
  setupPhase = status.phase;
  // A reloaded page during standby or its result shows the phone view again.
  if (setupPhase !== "idle" && $("api-source").value !== "windows-phone" &&
      (status.windows_phone_waiting === true || status.budget?.mode === "phone-user-operation")) {
    $("api-mode").value = "live"; $("api-fields").hidden = false; $("api-source").value = "windows-phone";
  }
  if ((status.type === "ready" || status.type === "setup") && typeof status.browser_audio_selected === "boolean")
    browserCallerSelected = status.browser_audio_selected;
  if (ok && ((status.action === "prepare" && setupPhase === "prepared") ||
             (status.type === "ready" && setupPhase === "prepared")))
    pendingProxySelection = status.private_proxy_selected === true;
  if ((ok && setupPhase === "idle" && ["cancel", "reset"].includes(status.action)) ||
      (!ok && status.action === "prepare")) pendingProxySelection = false;
  if (status.type === "ready" || status.type === "setup") {
    setupResult = setupPhase === "finished" && status.result && typeof status.result === "object" ? status.result : null;
    setupPreparationNonce = typeof status.preparation_nonce === "string" ? status.preparation_nonce : null;
    setupRunNonce = typeof status.run_nonce === "string" ? status.run_nonce :
      ["starting", "running", "stopping"].includes(setupPhase) ? setupRunNonce : null;
    setupRearmedBinding = status.rearmed_binding && typeof status.rearmed_binding.call_record_id === "string" &&
      Number.isInteger(status.rearmed_binding.connection_generation) ? status.rearmed_binding : null;
  }
  if (previousPhase !== "idle" && setupPhase === "idle") {
    for (const id of ["api-external-cost-confirmed", "api-spec", "api-live-consent", "api-backend-consent", "api-private-proxy"]) $(id).checked = false;
    $("beginner-terms").checked = $("beginner-cost").checked = false;
  }
  if (!["save-key", "delete-key"].includes(status.action)) {
    if (!ok) setupFailure = true;
    else if (status.action && status.action !== "status") setupFailure = false;
  }
  if (typeof status.test_backend === "boolean") setupTestBackend = status.test_backend;
  if (typeof status.windows_phone_available === "boolean") phoneAvailable = status.windows_phone_available;
  if (typeof status.windows_phone_package === "string") phonePackage = status.windows_phone_package;
  if (Object.hasOwn(status, "windows_phone_enable")) phoneEnable = typeof status.windows_phone_enable === "string" ? status.windows_phone_enable : null;
  if (typeof status.windows_phone_waiting === "boolean") phoneWaiting = status.windows_phone_waiting;
  if (Object.hasOwn(status, "fixed_line")) fixedLine = status.fixed_line && typeof status.fixed_line === "object" ? status.fixed_line : null;
  // A reloaded page during a standby shows the line that standby receives.
  if (fixedLine?.active) receptionLine = "fixed";
  else if (status.windows_phone_waiting === true) receptionLine = "smartphone";
  phoneLastSkip = status.phone_last_skip && typeof status.phone_last_skip === "object" ? status.phone_last_skip : null;
  phoneRouteCan = typeof status.phone_route_can === "boolean" ? status.phone_route_can : null;
phoneHeadset = status.phone_headset && typeof status.phone_headset === "object" && Array.isArray(status.phone_headset.devices) ? status.phone_headset : null;
  if (Object.hasOwn(status, "phone_headset_outdated")) phoneHeadsetOutdated = typeof status.phone_headset_outdated === "string" ? status.phone_headset_outdated : null;
  phoneLastMedia = status.phone_last_media && typeof status.phone_last_media === "object" ? status.phone_last_media : null;
  phoneSessionError = status.phone_session_error && typeof status.phone_session_error === "object" ? status.phone_session_error : null;
  phoneLastOutcome = status.phone_last_outcome && typeof status.phone_last_outcome === "object" ? status.phone_last_outcome : null;
  phoneLastAudio = status.phone_last_audio && typeof status.phone_last_audio === "object" ? status.phone_last_audio : null;
  const hangupBefore = JSON.stringify(phoneHangup);
  phoneHangup = status.phone_hangup && typeof status.phone_hangup === "object" ? status.phone_hangup : null;
  // The result is written to the history after the terminal record itself.
  if (phoneHangup?.recorded && JSON.stringify(phoneHangup) !== hangupBefore) refreshReceptionHistory({preserveDrafts: true});
  if (previousPhase !== "idle" && setupPhase === "idle") { phoneWizardConsent = false; $("phone-audio").checked = $("phone-cost").checked = false; }
  if (typeof status.key_state === "string") openaiKeyState = status.key_state;
  if (typeof status.gemini_key_state === "string") geminiKeyState = status.gemini_key_state;
  syncProviderKeyState();
  if (status.budget && typeof status.budget === "object")
    setupBudget = status.phase === "idle" && !personalBrowserCapability && status.browser_user_budget ?
      status.browser_user_budget : status.budget;
  const oldTrial = setupBudget?.mode === "external-self-confirmation";
  $("beginner-call-conditions").textContent =
    (oldTrial ? "gpt-live-1 / harema、受付処理 gpt-6-luna、出力上限1024。" : providerDefaults[selectedProvider()].text) +
    (oldTrial ? "この単回試験は接続後の会話300秒・usage420秒で停止を要求します。" :
      setupBudget?.mode === "browser-user-operation" ? "通常利用では会話時間・応答回数の上限を設けません。" :
      "時間条件は設定を確認してください。") +
    "接続は今回の明示操作ごとに1回で、自動再接続しません。";
  $("beginner-call-policy").textContent = oldTrial ?
    "単回試験は会話300秒・usage420秒で停止を要求します。自動再接続しません。" :
    setupBudget?.mode === "browser-user-operation" ?
      "通常利用に時間・応答回数の上限はありません。自動再接続しません。" :
      "接続は明示操作ごとに1回です。時間条件は設定を確認してください。自動再接続しません。";
  $("beginner-cost-text").textContent = oldTrial ?
    "音声会話と受付を含む費用を理解し、過去（他チャット分を含む）・不明／未確定・未反映・今回見込みを含め、不明分を0とせず累積30 USD以内をアプリ外で確認しました" :
    "音声会話と受付処理に料金が生じることを理解し、今回の接続に同意します";
  $("api-cost-text").textContent = oldTrial ?
    "過去の費用・未確定／未反映の費用・今回の見込みを含め、累積30 USD以内であることをアプリ外で確認しました" :
    "音声会話と受付処理に料金が生じることを理解し、今回の接続に同意します";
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
  if ($("api-source").value !== "windows-phone" && ["starting", "running", "stopping", "finished"].includes(setupPhase) && ["idle", "prepared"].includes(previousPhase)) $("api-panel").open = false;
  const live = $("api-mode").value === "live", editable = setupPhase === "idle" && !setupBusy;
  const phoneSelected = $("api-source").value === "windows-phone";
  const normalPhone = phoneNormal();
  applyPhoneDefaults();
  // An old incoming result or an active control status must not be replaced
  // by a stale setup-side waiting projection.
  const displayPhoneWaiting = phoneSelected && phoneWaiting && setupPhase === "starting" &&
    !setupBusy && !beginnerCancelRequested && !setupFailure && !beginnerError && connected && !!setupToken &&
    (!lastStatus || (lastStatus.entrypoint !== "incoming" && ["idle", "ended", "fault"].includes(lastStatus.state)));
  $("phone-timing").hidden = !normalPhone;
  $("api-trial-consents").hidden = normalPhone;
  $("legacy-elapsed").hidden = $("legacy-usage").hidden = normalPhone;
  document.body.dataset.phoneNormal = String(normalPhone);
  const gemini = selectedProvider() === "gemini";
  // Since v0.2.18 the text proxy is offered during every AI-answered call
  // (OpenAI with Responses gpt-6-luna); nothing is chosen beforehand.
  const proxyOffered = !gemini && $("api-backend").value === "responses" && $("api-backend-model").value.trim() === "gpt-6-luna";
  const proxyConsent = "会話中に文字で代弁を頼むと、その内容と必要な会話文字をOpenAI（Responses）へ送り、別に料金がかかります。" +
    "確認した「相手に伝える文」だけを通話中のAIに話させます。";
  $("beginner-proxy-note").textContent = gemini ? "Geminiでは文字による代弁を使えません。通常の会話は使えます。" :
    setupBudget?.mode !== "browser-user-operation" ? "" : proxyOffered ? proxyConsent : "今の設定では文字による代弁を使えません。";
  $("phone-proxy-note").textContent = gemini ? "Geminiのスマホ受付では文字による代弁を使えません。" :
    proxyOffered ? `${proxyConsent}1通話で解釈・審査は合計4回まで（1指示に2回）。枠を使い切っても通話は続き、追加の代弁は送りません。` :
    "今の設定では文字による代弁を使えません。";
  const phoneBackend = $("api-backend").value === "responses" ?
    (gemini ? "受付内容の整理：同じGeminiモデル" : `OpenAI Responses ${$("api-backend-model").value.trim() || "未入力"}`) :
    $("api-backend").value === "client" ? "追加の受付backendなし" : "受付backend未選択";
  $("phone-selection").textContent = normalPhone ?
    `今回の設定：${gemini ? "Google Gemini Live" : "OpenAI Live"} ${$("api-model").value.trim() || "未入力"} / 音声 ${$("api-voice").value.trim() || "未入力"} / ${phoneBackend} / 応答まで：${validAnswerWait(answerWait()) ? answerWait() + "秒" : "入力を確認"} / AI受付の経過時間：${phoneLimitText("phone-elapsed")} / Live利用時間：${phoneLimitText("phone-usage")}` : "";
  $("api-spec-text").textContent = normalPhone ? "今回のスマホ受付のモデル・音声と接続条件を確認しました" : "この試験のモデル・音声と接続条件を確認しました";
  $("api-live-consent-text").textContent = normalPhone ? "今回の待受で受付する各通話のLive課金利用を許可する" : "Liveの課金利用を今回1回だけ許可する";
  $("api-backend-consent-text").textContent = normalPhone ? "今回の待受で受付する各通話のResponses課金利用を許可する" : "Responsesの別途課金利用も今回1回だけ許可する";
  document.body.dataset.phoneUnavailable = String(phoneSelected && !lineReady() && setupPhase === "idle");
  $("phone-permission").hidden = !phoneSelected;
  $("phone-permission").disabled = !editable || !lineReady();
  $("phone-availability").textContent = phoneAvailable ? "試験用接続が利用可能です。実通話・課金は行いません。" : "この起動環境ではスマホ受付を開始できません。電話登録・AI接続・課金は行いません。";
  if (phoneAvailable && !setupTestBackend) $("phone-availability").textContent = "待受開始後、未応答の通話を受付した場合だけ外部AIに接続します。利用料が発生します。";
  if (!phoneAvailable && phoneSelected) {
    const why = {"absent":"Windowsにスマホ受付ワーカーが登録されていません。",
      "normal-release-unverified":"通常電話用ワーカーの承認済みビルドがまだありません。登録状態は未確認で、旧診断版には接続しません。",
      "normal-unsupported":"ワーカーの登録状態は未確認です。通常利用向けのスマホ受付はまだ対応していません。旧診断版を通常受付には使用しません。",
      "conflict":"既存のWindows登録と一致しません。上書きせず停止しています。",
      "identity-only":"登録名は一致しますが、この版のワーカー一式と一致しません。起動しません。",
      "build-match":"この版のワーカー一式を確認しました。実通話の開始はまだ有効ではありません。"};
    if (Object.hasOwn(why, phonePackage)) $("phone-availability").textContent = why[phonePackage] + " 電話登録・AI接続・課金は行いません。";
  }
  if (displayPhoneWaiting) $("phone-availability").textContent = "着信待受中。受話の直前にPCへの転送可否を確認します。";
  if (phoneSelected && setupPhase === "running") $("phone-availability").textContent =
    setupTestBackend ? "非課金fixtureの受付処理中です。実通話の成立を示すものではありません。" :
      "同意した設定で受付処理中です。外部AIの利用料が発生し得ます。終了・保存は別々に確認します。";
  if (phoneSelected && setupPhase === "stopping") $("phone-availability").textContent =
    "停止と所有資源の回収を確認中です。電話自体の終話や費用確定を示すものではありません。";
  if (phoneSelected && setupPhase === "finished" && setupResult?.reason === "phone-route-unavailable")
    $("phone-availability").textContent = "Windowsで通話音声をPCへ転送できることを確認できず、待受を終了しました。発信は不要です。";
  // A retained result belongs to the completed attempt, not this page's form selection.
  const phoneStartFailed = setupPhase === "finished" && setupResult?.phone_start_failed === true;
  const phoneCleanupConfirmed = phoneStartFailed && setupResult?.reason === "phone-start-failed" &&
    setupResult?.finalization === "not-started" && setupResult?.phone_cleanup_confirmed === true;
  const phoneRefusals = {
    "exclusive-access-unconfirmed": "ほかの受付処理と競合しないことを確認できず、待受を開始しませんでした。",
    "registration-present": "対象のスマホに既存の電話登録があるため、待受を開始しませんでした。その登録は変更していません。",
    "registration-unconfirmed": "対象のスマホの電話登録が空、または同じユーザーのDenwaMate所有であることを確認できず、待受を開始しませんでした。",
  };
  const phoneRefusal = phoneStartFailed && setupResult.reason === "cleanup-unconfirmed" &&
    setupResult.finalization === "unconfirmed" && setupResult.phone_cleanup_confirmed === false &&
    Object.hasOwn(phoneRefusals, setupResult.phone_start_reason) ?
    phoneRefusals[setupResult.phone_start_reason] + " 所有資源の回収は未確認です。" : "";
  if (phoneStartFailed) $("phone-availability").textContent = phoneRefusal || (phoneCleanupConfirmed ?
    "スマホ受付の待受を開始または継続できませんでした。今回の所有登録の解除と回収は確認しました。通話受付は行っていません。" :
    "スマホ受付の待受を開始または継続できず、停止や所有資源の回収も確認できません。終了したとは限りません。");
  if (phoneSelected && setupPhase === "finished" && setupResult?.finalization === "unconfirmed" && !phoneStartFailed)
    $("phone-availability").textContent = setupResult?.history_saved === true && setupResult?.channel_end_confirmed === true &&
      setupResult?.phone_call_ended === true && !setupResult?.phone_hangup ?
      "通話は終了し、受付履歴に保存しました。PC側の後片付けの一部は確認できていません（詳しくは「詳しく見る」）。" :
      "停止や所有資源の回収を確認できません。終了したとは限りません。";
  if (phoneStartFailed) $("phone-availability").textContent = "受付が停止しました。開始ボタン付近の停止情報を確認してください。";
  const pairing = phoneSelected ? phonePairingView() : null;
  if (pairing) $("phone-availability").textContent = pairing.title + "。" + pairing.detail;
  const shortUnsupported = live && $("api-source").value === "browser-pcm" && !setupTestBackend;
  if (editable && shortUnsupported) {
    $("api-technical-short").checked = false;
    $("api-managed-stop").checked = false;
    restoreShortTiming();
  }
  const normalBrowser = shortUnsupported && setupBudget?.mode !== "external-self-confirmation";
  if (editable && normalBrowser) { $("api-elapsed").value = "0"; $("api-usage").value = "0"; }
  $("api-external-confirmation").hidden = $("api-source").value !== "browser-pcm" || setupTestBackend;
  $("api-mode").disabled = !editable;
  for (const id of setupInputs) $(id).disabled = !editable;
  for (const id of ["phone-elapsed", "phone-usage", "phone-answer-wait", "phone-answer-save"]) $(id).disabled = !editable || !lineReady();
  // The fixed line has its own status; none of the smartphone worker texts apply.
  if (fixedSelected()) $("phone-availability").textContent = fixedStatusText();
  for (const id of ["api-elapsed", "api-usage"]) $(id).disabled = !editable || normalBrowser;
  $("api-technical-short").disabled = $("api-managed-stop").disabled = !editable || shortUnsupported;
  $("api-technical-unavailable").hidden = !shortUnsupported;
  const responses = $("api-backend").value === "responses";
  $("api-backend-model").disabled = !editable || !responses;
  $("api-backend-consent").disabled = !editable || !responses;
  $("api-private-proxy").disabled = !editable || !responses || gemini;
  $("api-external-consent").disabled = !editable || !["external-pcm", "browser-pcm"].includes($("api-source").value);
  const pjsip = $("api-source").value === "pjsip", pjsipPrepared = setupPhase === "prepared" && !!setupPjsipBinding;
  $("sip-fields").hidden = !pjsip && !pjsipPrepared;
  for (const id of sipInputs) $(id).disabled = !editable || !pjsip;
  $("sip-plan-state").textContent = pjsipPrepared ? `この単回設定のID: ${setupPjsipBinding}。開始条件は別途確認されます。` : "この内線設定の開始条件は別途確認されます。";
  const missing = missingSetup();
  $("api-check").disabled = !live || !editable || !setupToken || missing.length > 0;
  $("api-save-key").disabled = !editable || !setupToken || !$("api-key").value.trim();
  $("api-delete-key").disabled = setupBusy || !setupToken || !["idle", "prepared", "finished"].includes(setupPhase) || setupKeyState !== "saved";
  $("api-use-saved").disabled = !editable || setupKeyState !== "saved";
  if (setupKeyState !== "saved") $("api-use-saved").checked = false;
  $("api-key-state").textContent = {saved: "キーは保存済み（再表示しません）。", not_saved: "キーは保存されていません。", unavailable: "保存先を安全に確認できません。"}[setupKeyState] || "保存状態は不明です。";
  if ($("customer-key-edit").dataset.keyState !== setupKeyState) {
    $("customer-key-edit").open = setupKeyState !== "saved";
    $("customer-key-edit").dataset.keyState = setupKeyState;
  }

  if (["save-key", "delete-key"].includes(status.action)) {
    const action = status.action === "save-key" ? "保存" : "削除";
    $("customer-key-feedback").textContent = ok ? "キーの" + action + "を受け付けました。" :
      status.action === "save-key" ? "保存できませんでした。入力欄は消去されています。再入力して保存を再試行するか、入力したキーで開始できます。保存状態が不明なら画面との接続も確認してください。" :
      "削除できませんでした。保存状態と画面との接続を確認し、必要なら削除を再試行してください。";
  }
  const dotsReady = !setupManaged || (dotsAudio?.phase === "routed" && dotsAudio?.manual_confirmed);
  const browserPriceBlocked = setupBudget?.mode === "external-self-confirmation" && beginnerPriceState() !== "valid";
  $("api-start").disabled = !setupToken || setupPhase !== "prepared" || !setupOwnsPreparation || setupBusy || setupTestBackend || setupBudget?.allowed !== true || !dotsReady ||
    (["external-self-confirmation", "browser-user-operation", "phone-user-operation"].includes(setupBudget?.mode) && (!setupPreparationNonce || browserPriceBlocked));
  $("api-start").classList.toggle("primary", !setupTestBackend);
  $("api-start").textContent = normalPhone ? "スマホ受付の待受を開始" : "今回1回だけ実API試験を開始";
  // One step for the normal phone: from idle, the start button sends the
  // settings check and then starts automatically (same server checks).
  if (normalPhone && setupPhase === "idle") $("api-start").disabled = $("api-check").disabled;
  if (normalPhone && setupPhase === "finished") $("api-start").disabled = setupBusy || !setupToken;
  $("api-start-test").classList.toggle("primary", setupTestBackend);
  $("api-start-test").hidden = !setupTestBackend;
  $("api-start-test").disabled = setupPhase !== "prepared" || !setupOwnsPreparation || setupBusy || !setupTestBackend || !dotsReady ||
    (phoneSelected && !setupPreparationNonce);
  $("api-capability").textContent = setupTestBackend ? "テスト用設定・実API開始不可。非課金操作で同じrunnerを検査します。" : normalPhone ? "設定の確認だけでは接続しません。待受開始には本人の明示同意が必要です。" : "実API試験は本人の明示許可が必要です。";
  $("api-cancel").textContent = normalPhone ? "取消・待受を停止" : "取消・試験停止";
  $("api-cancel").disabled = !["prepared", "starting", "running", "stopping"].includes(setupPhase) || setupBusy ||
    (setupPhase === "prepared" && !setupOwnsPreparation);
  $("api-reset").disabled = setupPhase !== "finished" || setupBusy;
  $("api-check-reason").textContent = !setupToken ? "画面との設定接続を確認してください。" : !editable ? (normalPhone ? "確認中・待受中は設定を変更できません。取消・停止または結果確認のあとに戻れます。" : "確認中・試験中は設定を変更できません。取消・停止または結果確認のあとに戻れます。") : missing.length ? `設定を確認する前に必要です：${missing.join("、")}。上の設定欄から補ってください。` : "入力がそろいました。設定の確認だけではAPIに通信しません。";
  const refusal = setupBudget?.allowed === false ? setupBudget.reason : null;
  $("api-start-reason").textContent = !setupToken ? "設定接続を確認できないため開始できません。" :
    setupTestBackend ? "テスト用設定です。実APIには接続できません。非課金のローカル試験は、この画面の準備と開始条件がそろった場合に使えます。" :
    (["price_expired", "price_unknown"].includes(refusal) || (setupBudget?.allowed === true && browserPriceBlocked)) ? "価格根拠の期限切れ・不明のため実API試験は開始できません。" :
    refusal === "already_used" && setupBudget?.mode === "external-self-confirmation" ? "ブラウザ相手役の実API試験の単回枠は使用済みのため、開始できません。失敗した場合も使用済みのままです。キーを再入力しても解除されません。" :
    refusal === "pending" ? "試験の処理または終了が未確認のため開始できません。終了したとは限らないため状態を確認してください。" :
    refusal === "runtime_changed" ? "起動後に実行環境の変更が検出されたため開始できません。現在の状態を確認してください。" :
    refusal === "settings_mismatch" ? (pjsipPrepared ? "この固定内線設定の開始条件が一致していません。" :
      "計画と今回の設定が一致していません。gpt-live-1 / harema・gpt-6-luna・会話300秒・usage420秒など、準備した設定を確認してください。Dots用の計画では「Dotsと会話して試す」の音声接続・手動確認が必要です。") :
    refusal ? "開始条件を確認できないため、実API試験は開始できません。キーや設定の再入力で解消するとは限りません。" :
    !dotsReady ? "Dotsの対象音声と手動操作が未確認のため開始できません。準備した画面で音声接続と手動操作を確認してください。" :
    setupPhase === "idle" && setupBusy ? "操作を処理中です。完了までお待ちください。" :
    setupPhase === "idle" && setupFailure ? "直前の操作は拒否されました。上の設定と確認項目を見直し、「設定を確認（通信なし）」を押してください。" :
    setupPhase === "idle" && !live ? "模擬モードです。実APIを試す場合は「実API試験を設定」を選んでください。" :
    setupPhase === "idle" && missing.length ? "まず上の必要な入力・確認を完了してから「設定を確認（通信なし）」を押してください。" :
    setupPhase === "idle" ? "入力がそろいました。「設定を確認（通信なし）」を押してください。開始ボタンを押すまで実APIには接続しません。" :
    setupPhase === "prepared" && !setupOwnsPreparation ? "この画面では別の画面の準備を開始できません。準備した画面で状態を確認してください。" :
    ["external-self-confirmation", "browser-user-operation"].includes(setupBudget?.mode) && !setupPreparationNonce ? "この画面の準備を確認できないため開始できません。" :
    setupBudget?.allowed !== true ? "開始条件を確認できないため、実API試験は開始できません。キーや設定の再入力で解消するとは限りません。" :
    setupPhase !== "prepared" ? "先に「設定を確認（通信なし）」を完了してください。" :
    "実APIの開始には料金が生じます。この開始ボタンを押すまで接続しません。";
  if (normalPhone) $("api-start-reason").textContent = !setupToken ? "設定接続を確認できないため開始できません。" :
    refusal ? "待受の開始条件を確認できません。前の利用・終了状態や設定を確認してください。" :
    setupPhase === "idle" && setupBusy ? "操作を処理中です。完了までお待ちください。" :
    setupPhase === "idle" && setupFailure ? "直前の操作は拒否されました。設定と同意を確認してください。" :
    setupPhase === "idle" && missing.length ? "必要な設定と同意を確認してください。設定確認や表示だけでは接続しません。" :
    setupPhase === "idle" ? "「設定を確認（通信なし）」を押してください。待受開始を押すまで接続しません。" :
    setupPhase === "prepared" && !setupOwnsPreparation ? "別の画面の準備は開始できません。準備した画面で確認してください。" :
    setupPhase === "prepared" && (!setupPreparationNonce || setupBudget?.allowed !== true) ? "この画面の開始条件を確認できません。" :
    setupPhase === "prepared" ? "待受開始を押すまで接続しません。受付時は利用料が生じます。" :
    "待受の状態と停止・終了の確認をお待ちください。";
  const text = normalPhone ? {idle: "未確認。入力だけでは通信しません。",
    prepared: "設定の形式を確認しました。待受開始まで接続しません。",
    starting: displayPhoneWaiting ?
      "スマホの着信を待っています。受話の直前にPCへの転送可否を確認します。" :
      "スマホ受付の待受を準備中。停止できます。", running: "スマホ受付を処理中です。",
    stopping: "停止を要求しました。終了・回収の確認を待っています。", finished: "待受を終了しました。通話・保存・回収の確認状態を確認してください。"} :
    {idle: live ? "未確認。入力だけでは通信しません。" : "模擬モード。実APIには接続していません。",
    prepared: "形式を確認しました。認証・通信はしていません。開始するまで接続しません。",
    starting: "単回試験を準備中。停止できます。", running: "単回runnerを実行中。通話状態は下の画面を確認してください。",
    stopping: "停止を要求しました。終了・回収の確認を待っています。", finished: "試験終了。終了結果と対象channel・sessionの確認状態を確認してください。"};
  let output = text[setupPhase] || "状態を確認できません。";
  if (normalPhone && setupPhase === "finished" && setupResult?.finalization === "unconfirmed")
    output = "停止や所有資源の回収を確認できません。終了したとは限りません。";
  if (phoneStartFailed)
    output = phoneRefusal || (phoneCleanupConfirmed ? "待受の開始または継続に失敗しました。今回の所有登録の解除と回収は確認しました。" :
      "待受の開始または継続に失敗し、停止や所有資源の回収も未確認です。");
  if (pairing) output = pairing.title + "。" + pairing.detail;
  if (!ok) output = "操作を拒否しました。入力・許可・現在の試験状態を確認してください。 " + output;
  if (status.result && !pairing) {
    const r = status.result;
    const reasons = {completed: "通常の終了", error: "エラー", interrupted: "中断", "incoming-timeout": "時間切れ",
      "incoming-fault": "通話の異常", "cleanup-unconfirmed": "後片付けを確認できない", "phone-start-failed": "待受を開始できない",
      "phone-route-unavailable": "通話の音声をPCへ回せない", cancelled: "取り消し"};
    output += ` 理由: ${Object.hasOwn(reasons, r.reason) ? reasons[r.reason] : r.reason ? "その他" : "未確認"} / session: ${r.finalization || "未確認"} / 対象channel終話: ${r.channel_end_confirmed ? "確認" : "未確認"} / PBX回収: ${r.owned_pbx_stopped ? "確認" : "未確認"}`;
    output += ` / 接続試行: ${Number.isFinite(r.connection_attempts) ? r.connection_attempts : "未確認"} / 経過: ${Number.isFinite(r.elapsed_seconds) ? `${r.elapsed_seconds}秒` : "未確認"} / usage: ${Number.isFinite(r.usage_seconds) ? `${r.usage_seconds}秒` : "未確認"} / 費用記録: ${r.budget_recorded === true ? "保存" : r.budget_recorded === false ? "未確認" : "対象外"}`;
    if (r.elapsed_limit_exceeded === true) output += " / 時間内の回収は未確認";
    if (r.startup_diagnostic && typeof r.startup_diagnostic === "object") {
      const d = r.startup_diagnostic;
      const stages = {connect_attempt: "接続試行", ws_established: "接続の確立", session_start_sent: "開始の要求", session_started: "開始の応答"};
      const failures = {timeout: "時間切れ", dns: "DNS", tls: "TLS", connection_refused: "接続拒否",
        http_rejected: "HTTP拒否", session_rejected: "開始の拒否", thread_start: "開始処理失敗",
        sideband_unavailable: "観測用接続の開始失敗", primary_start_timeout: "開始の時間切れ",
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
  $("api-result-details").open = !normalPhone && !phoneStartFailed;
  $("api-check").textContent = "設定を確認（通信なし）";
  $("api-check").hidden = normalPhone;
  renderPhoneStatus();
  placePrivateProxy();
  dotsRender();
  // Setup and control can arrive in either order after a reload.
  if (lastStatus && previousBrowserCallerSelected !== browserCallerSelected) render(lastStatus);
  else renderJourney();
}
function setupSend(action, settings, fields = {}) {
  if (!setupToken || setupSocket?.readyState !== WebSocket.OPEN || (setupBusy && action !== "status")) return false;
  setupBusy = action !== "status";
  try { setupSocket.send(JSON.stringify({action, token: setupToken, ...fields, ...(settings ? {settings} : {})})); }
  finally { if (settings) { settings.key = null; if (settings.sip_profile) settings.sip_profile.password = null; } }
  return true;
}
$("api-mode").onchange = () => { $("api-fields").hidden = $("api-mode").value !== "live"; $("api-key").value = ""; $("sip-password").value = ""; setupRender({phase: setupPhase}); };
$("api-backend").onchange = () => { clearPhoneConsent(); if ($("api-backend").value !== "responses") { $("api-backend-model").value = ""; $("api-backend-consent").checked = false; $("api-private-proxy").checked = false; } setupRender({phase: setupPhase}); };
$("phone-audio").onchange = $("phone-cost").onchange = () => setupRender({phase: setupPhase});
$("api-source").onchange = () => { $("phone-audio").checked = $("phone-cost").checked = false; if (!["external-pcm", "browser-pcm"].includes($("api-source").value)) $("api-external-consent").checked = false; if ($("api-source").value !== "browser-pcm") $("api-external-cost-confirmed").checked = false; if ($("api-source").value !== "pjsip") { $("sip-password").value = ""; $("sip-consent").checked = false; } setupRender({phase: setupPhase}); };
$("api-technical-short").onchange = () => {
  if ($("api-technical-short").checked) {
    for (const id of ["api-elapsed", "api-usage"]) { shortTimingPrevious[id] = $(id).value; $(id).value = "120"; }
  } else restoreShortTiming();
  setupRender({phase: setupPhase});
};
for (const id of [...setupInputs, "api-use-saved"]) $(id).addEventListener("input", () => {
  if (["api-model", "api-voice", "api-backend", "api-backend-model"].includes(id)) clearPhoneConsent();
  if (id === "api-elapsed" || id === "api-usage") delete shortTimingPrevious[id];
  setupRender({phase: setupPhase});
});
for (const id of ["phone-elapsed", "phone-usage"]) $(id).addEventListener("input", () => {
  clearPhoneConsent();
  $("phone-timing-feedback").textContent = "表示中の時間はまだ保存されていません。以前の保存値は変更されません。";
  setupRender({phase: setupPhase});
});
$("phone-timing-save").onclick = () => {
  if (!phoneNormal() || setupPhase !== "idle" || setupBusy || !lineReady()) return;
  const elapsed = phoneSeconds("phone-elapsed"), usage = phoneSeconds("phone-usage");
  if (!validPhoneSeconds(elapsed) || !validPhoneSeconds(usage)) {
    $("phone-timing-feedback").textContent = "制限する項目には有効な秒数を入力してください。以前の保存値は変更されません。";
    return;
  }
  try {
    localStorage.setItem(phoneTimingKey, JSON.stringify({version: 1, elapsed, usage}));
    $("phone-timing-feedback").textContent = "2つの時間をこのブラウザに保存しました。同意は保存していません。";
  } catch (_) {
    $("phone-timing-feedback").textContent = "時間を保存できません。現在の表示値は使えますが、次回の復元は確認できません。";
  }
};
$("api-save-key").onclick = () => {
  const settings = {key: $("api-key").value, provider: selectedProvider()}; $("api-key").value = "";
  $("customer-key-feedback").textContent = "保存を確認中です。";
  try { if (!setupSend("save-key", settings)) $("customer-key-feedback").textContent = "設定に接続できず、保存できませんでした。入力欄は消去しました。"; }
  catch (_) { setupBusy = false; $("customer-key-feedback").textContent = "保存要求を送信できませんでした。入力欄は消去しました。"; }
  finally { settings.key = null; }
  setupRender({phase: setupPhase});
};
$("api-delete-key").onclick = () => {
  $("api-key").value = "";
  try { $("customer-key-feedback").textContent = setupSend("delete-key", {provider: selectedProvider()}) ? "削除を確認中です。" : "設定に接続できず、削除できませんでした。"; }
  catch (_) { setupBusy = false; $("customer-key-feedback").textContent = "削除要求を送信できませんでした。"; }
  setupRender({phase: setupPhase});
};
$("api-check").onclick = () => {
  if (phoneNormal() && missingSetup().length) return;
  browserCallerSelected = $("api-source").value === "browser-pcm";
  const settings = {key: $("api-key").value, model: $("api-model").value.trim(), voice: $("api-voice").value.trim(),
    backend: $("api-backend").value, backend_model: $("api-backend-model").value.trim(), source: $("api-source").value,
    elapsed: Number($("api-elapsed").value), usage: Number($("api-usage").value),
    spec_reviewed: $("api-spec").checked, live_consent: $("api-live-consent").checked, backend_consent: $("api-backend-consent").checked,
    private_proxy: $("api-private-proxy").checked, technical_short: $("api-technical-short").checked,
    managed_response_stop: $("api-managed-stop").checked, use_saved_key: $("api-use-saved").checked};
  // Phone reception and the PC conversation follow the choice; other routes stay OpenAI.
  settings.provider = ["windows-phone", "browser-pcm"].includes(settings.source) ? selectedProvider() : "openai";
  settings.gemini_paid = settings.provider === "gemini" && $("gemini-paid").checked;
  if (settings.source === "external-pcm") { settings.external_audio_consent = $("api-external-consent").checked; settings.managed_audio = true; }
  if (settings.source === "windows-phone") {
    if (!lineReady() || !$("phone-audio").checked || !$("phone-cost").checked) return;
    settings.phone_audio_consent = $("phone-audio").checked;
    settings.phone_cost_consent = $("phone-cost").checked;
    if (phoneNormal()) {
      settings.phone_answer_wait = answerWait();
      settings.elapsed = phoneSeconds("phone-elapsed");
      settings.usage = phoneSeconds("phone-usage");
      settings.spec_reviewed = settings.live_consent = settings.phone_cost_consent;
      settings.backend_consent = settings.phone_cost_consent && settings.backend === "responses";
        settings.technical_short = settings.managed_response_stop = false;
    }
  }
  if (settings.source === "windows-phone" && fixedSelected()) settings.source = "fixed-line";
  if (settings.source === "browser-pcm") { settings.source = "external-pcm"; settings.external_audio_consent = $("api-external-consent").checked; settings.managed_audio = false; settings.browser_audio = true; if (!setupTestBackend) { settings.budget_mode = setupBudget?.mode === "external-self-confirmation" ? "external-self-confirmation" : "browser-user-operation"; settings.external_cost_confirmed = $("api-external-cost-confirmed").checked; } }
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
  let sent = false;
  try { sent = setupSend("prepare", settings); if (!sent) $("api-status").textContent = "設定接続がありません。キーは消去しました。"; }
  catch (_) { setupBusy = false; $("api-status").textContent = "設定を送信できませんでした。キーは消去しました。"; }
  finally { settings.key = null; if (settings.sip_profile) settings.sip_profile.password = null; }
  if (!sent && beginnerAutoStart) {
    beginnerAutoStart = false;
    $("api-private-proxy").checked = false;
    beginnerError = "開始の準備を送信できませんでした。画面との接続を確認してください。";
  }
  setupRender({phase: setupPhase});
};
$("api-start").onclick = () => {
  if (phoneNormal() && setupPhase === "finished") {
    // Leave the previous result. The next standby starts from the wizard's
    // consent screen, never directly from here.
    if (setupBusy || !setupToken) return;
    setupSend("reset");
    return;
  }
  if (phoneNormal() && setupPhase === "idle") {
    if ($("api-check").disabled) return;
    beginnerAutoStart = true; beginnerError = "";
    $("api-check").onclick();
    return;
  }
  releaseAudio(); setupRunNonce = setupPreparationNonce; setupSend("start", null, ["external-self-confirmation", "browser-user-operation", "phone-user-operation"].includes(setupBudget?.mode) ? {nonce: setupPreparationNonce} : {}); setupRender({phase: setupPhase}); };
$("api-start-test").onclick = () => { releaseAudio(); setupRunNonce = setupPreparationNonce; setupSend("start-test", null, $("api-source").value === "windows-phone" ? {nonce: setupPreparationNonce} : {}); setupRender({phase: setupPhase}); };
$("api-cancel").onclick = () => { if (!$("api-cancel").disabled) { $("api-key").value = ""; $("sip-password").value = ""; setupSend("cancel", null, {nonce: setupRunNonce}); setupRender({phase: setupPhase}); } };
$("api-reset").onclick = () => { renderJourney(); if (!$("api-reset").disabled) { setupSend("reset"); setupRender({phase: setupPhase}); } };
// First-time setup wizard: one decision per screen, always the same three
// buttons. It fills the existing setup controls and starts the standby through
// the same checked path; it does not add a second way to connect.
const wizardDoneKey = "denwamate.setup-wizard-done.v1";
const wizardNames = ["line", "provider", "key", "paid", "hgw", "phone", "consent", "start"];
const wizardTitles = {line: "着信の相手を選ぶ", provider: "電話に出るAIを選ぶ", key: "AIのキーを入れる", paid: "有料枠のキーか確認する",
  hgw: "固定電話（ひかり電話のルーター）の設定", phone: "スマホの着信を受けられるか確認する",
  consent: "同意と料金の確認", start: "待受を始める"};
const wizardHgwFields = [["wizard-hgw-address", "hgw"], ["wizard-hgw-extension", "extension"], ["wizard-hgw-user", "user_id"],
  ["wizard-hgw-handset", "handset_extension"], ["wizard-hgw-caller", "caller_extension"], ["wizard-hgw-caller-user", "caller_user_id"]];
function wizardLineReady(line) { return line === "fixed" ? !!fixedLine?.settings : phoneAvailable; }
function wizardHgwFill() {
  const saved = fixedLine?.settings || {};
  for (const [id, name] of wizardHgwFields) $(id).value = saved[name] || "";
  $("wizard-hgw-password").value = $("wizard-hgw-caller-password").value = "";
  $("wizard-hgw-handoff").open = !!saved.caller_extension;
}
function wizardHgwComplete() {
  const value = id => $(id).value.trim();
  const saved = fixedLine?.settings;
  return !!(value("wizard-hgw-address") && value("wizard-hgw-extension") && value("wizard-hgw-user") &&
    ($("wizard-hgw-password").value || saved?.password_saved));
}
function wizardSaveHgw() {
  // Unchanged, saved and already checked: move on even after a failed check
  // (the standby keeps trying to register and shows its state).
  if (!wizard.hgwDirty && fixedLine?.settings && wizard.hgwChecked) { wizardMove(1); return; }
  if (!wizard.hgwDirty && fixedLine?.settings) { wizardCheckHgw(); return; }
  const values = {password: $("wizard-hgw-password").value, caller_password: $("wizard-hgw-caller-password").value};
  for (const [id, name] of wizardHgwFields) values[name] = $(id).value.trim();
  const wait = Number(wizard.answerWait);
  values.ring_seconds = validAnswerWait(wait) ? wait : 10;
  $("wizard-hgw-password").value = $("wizard-hgw-caller-password").value = "";
  wizard.hgwSaving = true; wizard.hgwChecked = false;
  try {
    if (!setupSend("save-fixed-line", values)) {
      wizard.hgwSaving = false; wizard.feedback = "設定を保存できませんでした。画面との接続を確認してください。";
    }
  } finally { values.password = values.caller_password = null; }
}
function wizardCheckHgw() {
  wizard.hgwChecking = true; wizard.hgwCheckSeen = false; wizard.hgwChecked = false;
  if (!setupSend("check-fixed-line")) {
    wizard.hgwChecking = false; wizard.feedback = "登録を確かめられませんでした。画面との接続を確認してください。";
  }
}
function wizardStored(key) { try { return localStorage.getItem(key); } catch (_) { return null; } }
function wizardStore(key, value) { try { localStorage.setItem(key, value); } catch (_) { /* The choice still applies to this visit. */ } }
function wizardKeyState(provider) { return provider === "gemini" ? geminiKeyState : openaiKeyState; }
function wizardModels(provider) {
  const d = providerDefaults[provider];
  return {model: d.model, voice: d.voice, backend: "responses", backendModel: d.backendModel || d.model};
}
function wizardDraft() {
  const provider = storedProvider();
  let timing = {};
  try {
    const data = JSON.parse(wizardStored(phoneTimingKey));
    if (data?.version === 1 && validPhoneSeconds(data.elapsed) && validPhoneSeconds(data.usage)) timing = data;
  } catch (_) { /* Unreadable saved limits fall back to the visible defaults. */ }
  const wait = Number(wizardStored(phoneAnswerKey));
  wizardHgwFill();
  const draft = {step: "line", line: receptionLine, hgwDirty: false, hgwSaving: false, hgwChecking: false,
    hgwCheckSeen: false, hgwChecked: false,
    provider, paid: wizardStored(geminiPaidKey) === "1", consent: false,
    answerWait: validAnswerWait(wait) ? String(wait) : "5", elapsed: timing.elapsed ? String(timing.elapsed) : "",
    usage: timing.usage ? String(timing.usage) : "", ...wizardModels(provider),
    saving: false, starting: false, confirming: false, feedback: "", detail: ""};
  $("wizard-key").value = "";
  $("wizard-advanced").open = false;
  return draft;
}
function wizardSteps() {
  return wizardNames.filter(name => (name !== "paid" || wizard.provider === "gemini") &&
    (name !== "hgw" || wizard.line === "fixed") && (name !== "phone" || wizard.line === "smartphone"));
}
function wizardCanAdvance() {
  if (wizard.step === "key") return !!$("wizard-key").value.trim() || wizardKeyState(wizard.provider) === "saved";
  if (wizard.step === "paid") return wizard.paid;
  if (wizard.step === "hgw") return !wizard.hgwSaving && !wizard.hgwChecking && wizardHgwComplete();
  if (wizard.step === "phone") return phoneAvailable;
  if (wizard.step === "consent") return wizard.consent;
  if (wizard.step === "start") return wizard.consent && wizardLineReady(wizard.line) && wizardKeyState(wizard.provider) === "saved" &&
    beginnerPriceState() === "valid";
  return true;
}
function wizardBlockedReason() {
  if (wizard.saving) return "キーを保存しています。";
  if (wizard.hgwSaving) return "固定電話の設定を保存しています。";
  if (wizard.hgwChecking) return "ルーターに内線を登録できるか確かめています（15秒ほど）。";
  if (wizard.starting) return "待受を始める準備をしています。";
  if (wizard.step === "hgw" && wizardCanAdvance()) {
    if (wizard.hgwChecked && !wizard.hgwDirty && fixedLine?.check?.state !== "registered")
      return "入力を直して「次へ」を押すと、もう一度確かめます。このまま「次へ」を押すと先に進みます（待受中も登録を続けます）。";
    return "「次へ」を押すと設定を保存し、ルーターに登録できるかを確かめます。";
  }
  if (wizardCanAdvance()) return "";
  if (wizard.step === "key") return wizardKeyState(wizard.provider) === "unavailable" ?
    "キーの保存場所を確認できません。キーを入力してください。" : "キーを入力すると「次へ」を押せます。";
  if (wizard.step === "paid" || wizard.step === "consent") return "チェックを入れると「次へ」を押せます。";
  if (wizard.step === "hgw") return "ルーターのアドレス・内線番号・ユーザID・パスワードを入れると「次へ」を押せます。";
  if (wizard.step === "phone") return "準備ができると「次へ」を押せます。";
  if (!wizard.consent) return "「前へ」で同意をもう一度確認してください。";
  if (!wizardLineReady(wizard.line)) return wizard.line === "fixed" ? "「前へ」で固定電話の設定を確認してください。" :
    "「前へ」でスマホ受付の状態を確認してください。";
  return "「前へ」でAIのキーを確認してください。";
}
function wizardPhoneHelp() {
  if (phoneAvailable) return "スマホとこのPCをBluetoothでつないでおいてください。";
  const local = "このPCのマイクでAIの受付を試すだけなら、上の「設定」の「このPCで会話する」を使えます。";
  if (phoneEnable === "available")
    return "下の「このPCでスマホ受付を有効にする」を押すと、Windowsに確認の画面が出ます。内容を読み、登録する場合は「はい」を選んでください。登録できると、この画面に数秒で反映されます。\n" + local;
  if (phoneEnable === "requested" || phoneEnable === "opened")
    return "Windowsに出た「スマホ受付を有効にする」の画面で操作してください（ほかの窓の後ろに隠れていることがあります）。登録できると、この画面に数秒で反映されます。";
  if (["conflict", "identity-only", "build-match", "normal-release-unverified", "normal-unsupported"].includes(phonePackage))
    return "スマホ受付の部品がこの版と合っていません。タスクトレイ（画面右下）のDenwaMateで「終了」を選んでから、DenwaMateを起動し直してください。入れ替えの確認画面が出ます。\n" + local;
  const lead = phonePackage === "absent" ? "次の順に準備してください。" :
    "スマホの着信を受けられるのはWindows版です。Windowsで次の順に準備してください。";
  return lead + "\n1. タスクトレイ（画面右下）のDenwaMateのアイコンを右クリックする\n2. 「スマホ受付を有効にする」を選び、確認の画面で「はい」を選ぶ\n3. この画面に反映されないときは、DenwaMateを終了して起動し直す\n" + local;
}
function wizardSet(id, value) { if ($(id).value !== value) $(id).value = value; }
function wizardRender(open) {
  document.body.dataset.wizard = String(open);
  $("wizard").hidden = !open;
  if (!open) { if (wizard) wizard.confirming = false; return; }
  if (!wizard) {
    wizard = wizardDraft();
    // Someone who finished the setup before starts at the consent screen.
    if (wizardStored(wizardDoneKey) === "1" && wizardKeyState(wizard.provider) === "saved" &&
        (wizard.provider !== "gemini" || wizard.paid) && wizardLineReady(wizard.line)) wizard.step = "consent";
  }
  const steps = wizardSteps(), index = Math.max(0, steps.indexOf(wizard.step));
  wizard.step = steps[index];
  $("wizard-progress").textContent = `${index + 1}/${steps.length}`;
  $("wizard-title").textContent = wizardTitles[wizard.step];
  for (const name of wizardNames) $("wizard-step-" + name).hidden = name !== wizard.step;
  const gemini = wizard.provider === "gemini", company = gemini ? "Google" : "OpenAI";
  const busy = wizard.saving || wizard.starting;
  $("wizard-openai").checked = !gemini; $("wizard-gemini").checked = gemini;
  const fixed = wizard.line === "fixed";
  $("wizard-line-fixed").checked = fixed; $("wizard-line-smartphone").checked = !fixed;
  const saved = fixedLine?.settings;
  $("wizard-hgw-state").textContent = saved ?
    `設定は保存済みです（ルーター ${saved.hgw}・内線${saved.extension}）。変えないときは、そのまま「次へ」を押してください。` :
    "まだ設定がありません。先にルーターで内線を作ってから、下に入力してください。";
  $("wizard-hgw-guide").open = !saved;
  if (!wizard.hgwDirty && saved && !$("wizard-hgw-address").value) wizardHgwFill();
  $("wizard-hgw-check").textContent = fixedCheckText(fixedLine?.check);
  $("wizard-hgw-network").textContent = fixedNetworkText();
  $("wizard-hgw-network").dataset.ready = String(!fixedNetworkText());
  $("wizard-hgw-network-enable").hidden = !fixedNetworkText() || fixedLine?.network?.request !== "available";
  $("wizard-hgw-network-enable").disabled = !setupToken || setupBusy || wizard.hgwSaving || wizard.hgwChecking;
  $("wizard-hgw-check").dataset.ready = String(fixedLine?.check?.state === "registered");
  $("wizard-start-lead").textContent = fixed ?
    "準備ができました。「待受を始める」を押すと、固定電話の着信を待ちます。待受中はこの画面を開いたままにしてください。" :
    "準備ができました。「待受を始める」を押すと、スマホの着信を待ちます。";
  $("wizard-key-guide").textContent = gemini ?
    "Google AI Studio（aistudio.google.com）の「Get API key」で作ったキーを貼り付けます。" :
    "OpenAIの管理画面（platform.openai.com）の「API keys」で作ったキーを貼り付けます。";
  $("wizard-key-state").textContent = wizardKeyState(wizard.provider) === "saved" ?
    `${company}のキーは保存済みです。入れ直さないときは、そのまま「次へ」を押してください。` :
    wizardKeyState(wizard.provider) === "unavailable" ? `${company}のキーの保存状態を確認できません。` :
    `${company}のキーはまだ保存されていません。`;
  $("wizard-paid").checked = wizard.paid;
  $("wizard-phone-state").textContent = phoneAvailable ?
    "このPCは、スマホの着信を受ける準備ができています。" : "このPCは、まだスマホの着信を受けられません。";
  $("wizard-phone-state").dataset.ready = String(phoneAvailable);
  $("wizard-phone-help").textContent = wizardPhoneHelp();
  $("wizard-phone-enable").hidden = phoneAvailable || !["available", "requested", "opened"].includes(phoneEnable);
  $("wizard-phone-enable").disabled = phoneEnable === "requested" || !setupToken || setupBusy;
  $("wizard-phone-detail").textContent = $("phone-availability").textContent;
  const proxyPossible = !gemini && wizard.backend === "responses" && wizard.backendModel.trim() === "gpt-6-luna";
  $("wizard-destination").textContent = gemini ?
    "相手の声と、用件の整理に使う会話は、Google（Gemini Live）へ送ります。" :
    "相手の声はOpenAI（Live）へ送ります。" + (wizard.backend === "responses" ? "用件を整理するため、会話の文字もOpenAI（Responses）へ送ります。" : "") +
    (proxyPossible ? "通話中に文字で代弁を頼んだときは、その内容と必要な会話の文字もOpenAI（Responses）へ送ります。" : "");
  $("wizard-price").textContent = `電話を受けるたびに、${company}の利用料がかかります（定額ではありません）。` +
    (proxyPossible ? "文字で代弁を頼んだときは、その分の料金も別にかかります（1通話で解釈・審査は合計4回まで）。" : "") +
    "このアプリでは金額の上限を設定できません。";
  $("wizard-consent").checked = wizard.consent;
  wizardSet("wizard-answer-wait", wizard.answerWait); wizardSet("wizard-elapsed", wizard.elapsed);
  wizardSet("wizard-usage", wizard.usage); wizardSet("wizard-model", wizard.model);
  wizardSet("wizard-voice", wizard.voice); wizardSet("wizard-backend", wizard.backend);
  wizardSet("wizard-backend-model", wizard.backendModel);
  $("wizard-backend-model").disabled = busy || gemini || wizard.backend !== "responses";
  for (const id of ["wizard-openai", "wizard-gemini", "wizard-key", "wizard-paid", "wizard-consent",
    "wizard-answer-wait", "wizard-elapsed", "wizard-usage", "wizard-model", "wizard-voice", "wizard-backend",
    "wizard-line-fixed", "wizard-line-smartphone", "wizard-hgw-password", "wizard-hgw-caller-password",
    ...wizardHgwFields.map(([id]) => id)])
    $(id).disabled = busy || wizard.hgwSaving || wizard.hgwChecking;
  $("wizard-summary-ai").textContent = `AI：${gemini ? "Google Gemini" : "OpenAI"}`;
  $("wizard-summary-wait").textContent = fixed ?
    `家の電話と一緒に鳴らし、着信から${wizard.answerWait || "?"}秒、本人が出なければAIが出ます。` :
    `着信から${wizard.answerWait || "?"}秒、本人が出なければAIが出ます。`;
  $("wizard-summary-proxy").textContent = proxyPossible ?
    "文字で代わりに伝える機能：AIが応対している通話中にいつでも使えます（送ったときだけ別に料金がかかります）。" :
    gemini ? "文字で代わりに伝える機能：Geminiでは使えません。" : "文字で代わりに伝える機能：今の詳しい設定（用件を整理しない等）では使えません。";
  $("wizard-next").textContent = wizard.step === "start" ? "待受を始める" : "次へ";
  $("wizard-back").disabled = busy || wizard.hgwSaving || wizard.hgwChecking || index === 0;
  $("wizard-next").disabled = busy || !wizardCanAdvance();
  $("wizard-cancel").disabled = busy || wizard.hgwSaving || wizard.hgwChecking;
  $("wizard-feedback").textContent = wizard.feedback || wizardBlockedReason();
  $("wizard-error").hidden = !wizard.detail;
  $("wizard-error-detail").textContent = wizard.detail;
  $("wizard-buttons").hidden = wizard.confirming;
  $("wizard-confirm").hidden = !wizard.confirming;
}
function wizardMove(offset) {
  const steps = wizardSteps(), index = steps.indexOf(wizard.step) + offset;
  if (index < 0 || index >= steps.length) return;
  wizard.step = steps[index];
  wizard.feedback = wizard.detail = "";
  $("wizard-key").value = "";
}
function wizardFail(text) {
  wizard.starting = false; phoneWizardConsent = false;
  wizard.feedback = text;
  wizard.detail = [$("api-start-reason").textContent, $("api-status").textContent].filter(Boolean).join(" ");
  setupFailure = false; beginnerError = ""; beginnerAutoStart = false;
  if (setupPhase === "prepared" && setupOwnsPreparation) setupSend("cancel", null, {nonce: setupRunNonce});
}
function wizardStart() {
  const wait = Number(wizard.answerWait);
  const seconds = value => value.trim() === "" ? 0 : Number(value);
  if (!validAnswerWait(wait) || !validPhoneSeconds(seconds(wizard.elapsed)) || !validPhoneSeconds(seconds(wizard.usage))) {
    wizard.feedback = "詳しい設定の秒数を確認してください。";
    $("wizard-advanced").open = true;
    return;
  }
  applyProvider(wizard.provider, true);
  if (wizard.provider === "gemini") { $("gemini-paid").checked = wizard.paid; wizardStore(geminiPaidKey, "1"); }
  receptionLine = wizard.line;
  wizardStore(receptionLineKey, wizard.line);
  $("api-mode").value = "live"; $("api-fields").hidden = false;
  $("api-source").value = "windows-phone";
  $("api-source").onchange();
  // Only the checked consent screen of this wizard enables the phone consent.
  phoneWizardConsent = wizard.consent === true;
  $("api-key").value = "";
  $("api-model").value = wizard.model.trim(); $("api-voice").value = wizard.voice.trim();
  $("api-backend").value = wizard.backend;
  $("api-backend-model").value = wizard.backend !== "responses" ? "" :
    wizard.provider === "gemini" ? wizard.model.trim() : wizard.backendModel.trim();
  $("phone-answer-wait").value = String(wait);
  $("phone-elapsed").value = wizard.elapsed.trim(); $("phone-usage").value = wizard.usage.trim();
  $("phone-answer-save").onclick();
  $("phone-timing-save").onclick();
  setupRender({phase: setupPhase});
  if ($("api-start").disabled) {
    phoneWizardConsent = false;
    wizard.feedback = "待受を始められません。設定を確認してください。";
    wizard.detail = missingSetup().join("、") || $("api-start-reason").textContent;
    return;
  }
  wizard.starting = true; wizard.feedback = wizard.detail = "";
  $("api-start").onclick();
  if (!beginnerAutoStart && !setupBusy) wizardFail("待受を始める要求を送れませんでした。画面との接続を確認してください。");
}
function wizardAfterSetup(event) {
  if (!wizard) return;
  if (wizard.saving && event.action === "save-key") {
    wizard.saving = false;
    if (event.ok !== false) wizardMove(1);
    else wizard.feedback = "キーを保存できませんでした。もう一度入力して「次へ」を押してください。";
  }
  if (wizard.hgwSaving && event.action === "save-fixed-line") {
    wizard.hgwSaving = false;
    if (event.ok === false) wizard.feedback = "設定を保存できませんでした。ルーターのアドレス（例：192.168.1.1）、内線番号（1〜99）、" +
      "ユーザIDとパスワード（半角の英字・数字・-・_）を確認してください。受話器に回す設定は、3つの内線番号をすべて別にします。";
    else { wizard.hgwDirty = false; wizardHgwFill(); wizardCheckHgw(); }
  }
  if (wizard.hgwChecking) {
    if (event.action === "check-fixed-line" && event.ok === false) {
      wizard.hgwChecking = false; wizard.hgwChecked = true;
      wizard.feedback = "いまは登録を確かめられません（待受中は待受の画面に登録状態が出ます）。";
    } else if (fixedLine?.check?.state === "checking") wizard.hgwCheckSeen = true;
    else if (wizard.hgwCheckSeen && fixedLine?.check) {
      wizard.hgwChecking = false; wizard.hgwChecked = true;
      if (fixedLine.check.state === "registered") { wizardMove(1); wizard.feedback = fixedCheckText(fixedLine.check); }
    }
  }
  if (!wizard.starting) return;
  const failed = "待受を始められませんでした。時間をおいて、もう一度「待受を始める」を押してください。";
  if (event.action === "prepare" && (event.ok === false || (!setupBusy && setupPhase === "prepared"))) wizardFail(failed);
  else if (event.action === "start" || event.action === "start-test") {
    if (event.ok === false) wizardFail(failed);
    else { wizardStore(wizardDoneKey, "1"); wizard = null; }
  }
}
for (const [id, provider] of [["wizard-openai", "openai"], ["wizard-gemini", "gemini"]]) $(id).onchange = () => {
  if (!wizard || wizard.provider === provider) return;
  Object.assign(wizard, {provider, consent: false, feedback: "", detail: ""}, wizardModels(provider));
  $("wizard-key").value = "";
  renderJourney();
};
$("wizard-key").addEventListener("input", () => { if (wizard) { wizard.feedback = ""; renderJourney(); } });
for (const [id, line] of [["wizard-line-fixed", "fixed"], ["wizard-line-smartphone", "smartphone"]]) $(id).onchange = () => {
  if (!wizard || wizard.line === line) return;
  wizard.line = line; wizard.feedback = wizard.detail = "";
  renderJourney();
};
for (const id of ["wizard-hgw-password", "wizard-hgw-caller-password", ...wizardHgwFields.map(([id]) => id)])
  $(id).addEventListener("input", () => { if (wizard) { wizard.hgwDirty = true; wizard.hgwChecked = false; wizard.feedback = ""; renderJourney(); } });
for (const [id, name] of [["wizard-paid", "paid"], ["wizard-consent", "consent"]])
  $(id).onchange = () => { if (wizard) { wizard[name] = $(id).checked; wizard.feedback = ""; renderJourney(); } };
for (const [id, name] of [["wizard-answer-wait", "answerWait"], ["wizard-elapsed", "elapsed"], ["wizard-usage", "usage"],
  ["wizard-model", "model"], ["wizard-voice", "voice"], ["wizard-backend", "backend"], ["wizard-backend-model", "backendModel"]])
  $(id).addEventListener("input", () => {
    if (!wizard) return;
    wizard[name] = $(id).value; wizard.feedback = wizard.detail = "";
    // What is sent, what it costs or when it stops changed: ask again.
    if (name !== "answerWait") wizard.consent = false;
    if (name === "model" && wizard.provider === "gemini") wizard.backendModel = wizard.model;
    if (name === "backend") wizard.backendModel = wizard.backend === "responses" ? wizardModels(wizard.provider).backendModel : "";
    renderJourney();
  });
$("wizard-next").onclick = () => {
  if (!wizard || $("wizard-next").disabled) return;
  wizard.feedback = wizard.detail = "";
  if (wizard.step === "start") wizardStart();
  else if (wizard.step === "hgw") wizardSaveHgw();
  else if (wizard.step === "key" && $("wizard-key").value.trim()) {
    applyProvider(wizard.provider, true);
    $("api-key").value = $("wizard-key").value; $("wizard-key").value = "";
    wizard.saving = true;
    $("api-save-key").onclick();
    if (!setupBusy) { wizard.saving = false; wizard.feedback = "キーを保存できませんでした。画面との接続を確認してください。"; }
  } else wizardMove(1);
  renderJourney();
};
$("wizard-hgw-network-enable").onclick = () => {
  if (!$("wizard-hgw-network-enable").disabled && setupSend("enable-fixed-line-network")) $("wizard-hgw-network-enable").disabled = true;
};
$("wizard-phone-enable").onclick = () => {
  if (!$("wizard-phone-enable").disabled && setupSend("enable-phone-reception")) $("wizard-phone-enable").disabled = true;
};
$("wizard-back").onclick = () => { if (wizard && !$("wizard-back").disabled) { wizardMove(-1); renderJourney(); } };
$("wizard-cancel").onclick = () => { if (wizard && !$("wizard-cancel").disabled) { wizard.confirming = true; renderJourney(); } };
$("wizard-confirm-no").onclick = () => { if (wizard) { wizard.confirming = false; renderJourney(); } };
$("wizard-confirm-yes").onclick = () => {
  if (!wizard) return;
  // Only this visit's input is dropped; saved keys and history stay.
  wizard = wizardDraft();
  $("api-key").value = "";
  renderJourney();
};
$("phone-return").onclick = () => { if (!$("phone-return").hidden && setupSend("reset")) setupRender({phase: setupPhase}); };
$("beginner-key-settings").onclick = () => {
  showWorkspace("settings");
  $("other-features").open = true; $("api-panel").open = true;
  if (setupPhase === "idle" && !setupBusy) { $("api-mode").value = "live"; $("api-fields").hidden = false; setupRender({phase: setupPhase}); }
  $("api-panel").scrollIntoView();
};
$("phone-release").onclick = () => {
  if (!$("phone-release").disabled && setupSend("confirm-phone-release")) $("phone-release").disabled = true;
};
$("beginner-phone").onclick = () => {
  // Shown after a finished PC conversation: opening the setup screens is not a
  // preparation, consent or connection.
  if ($("beginner-phone").disabled) return;
  wizardForced = true;
  $("beginner-result").hidden = true;
  showWorkspace("reception");
  renderJourney();
};
$("beginner-start").onclick = () => {
  if ($("beginner-start").disabled) return;
  beginnerCancelled = false; beginnerError = "";
  $("beginner-terms").checked = $("beginner-cost").checked = false;
  $("beginner-result").hidden = true; $("beginner-confirm").hidden = false;
  renderJourney();
};
$("beginner-back").onclick = () => {
  $("beginner-confirm").hidden = true;
  $("beginner-terms").checked = $("beginner-cost").checked = false;
  renderJourney();
};
for (const id of ["beginner-terms", "beginner-cost", "result-unsaved-ack"]) $(id).addEventListener("input", () => renderJourney());
$("beginner-confirm-start").onclick = () => {
  renderJourney();
  if ($("beginner-confirm-start").disabled) return;
  // These fixed values and confirmations describe this explicit browser-caller
  // request. The server still validates the captured settings and nonce.
  $("api-mode").value = "live"; $("api-fields").hidden = false;
  // The ordinary PC conversation follows the provider choice; the older
  // self-confirmation experiment keeps its fixed OpenAI values.
  const legacyMode = setupBudget?.mode === "external-self-confirmation";
  applyProvider(legacyMode ? "openai" : storedProvider(), false);
  $("api-source").value = "browser-pcm";
  if (selectedProvider() === "openai") {
    $("api-model").value = legacyMode ? "gpt-live-1" : "gpt-live-1.1"; $("api-voice").value = "harema";
    $("api-backend").value = "responses"; $("api-backend-model").value = "gpt-6-luna";
  }
  // The injected test backend still requires bounded fixture timing. The
  // ordinary browser-user-operation route remains unbounded by trial limits.
  const legacyTrial = setupTestBackend || setupBudget?.mode === "external-self-confirmation";
  $("api-elapsed").value = legacyTrial ? "300" : "0"; $("api-usage").value = legacyTrial ? "420" : "0";
  shortTimingPrevious = {};
  // The beginner route never inherits a previous detailed-mode opt-in. The
  // server offers the text proxy in every normal call it supports (v0.2.18).
  $("api-private-proxy").checked = false;
  $("api-technical-short").checked = $("api-managed-stop").checked = false;
  $("api-use-saved").checked = setupKeyState === "saved" && !$("api-key").value.trim();
  $("api-spec").checked = $("api-external-consent").checked = $("beginner-terms").checked;
  $("api-live-consent").checked = $("api-backend-consent").checked = $("api-external-cost-confirmed").checked = $("beginner-cost").checked;
  setupRender({phase: setupPhase});
  if ($("api-check").disabled) { beginnerError = "開始条件を確認できません。キーと設定を確認してください。"; renderJourney(); return; }
  beginnerAutoStart = true; beginnerError = ""; beginnerCancelled = false;
  $("beginner-confirm").hidden = true;
  $("api-check").onclick();
};
$("beginner-stop").onclick = () => {
  if ($("beginner-stop").disabled || $("beginner-stop").hidden) return;
  beginnerAutoStart = false; beginnerCancelRequested = true; beginnerError = "";
  $("beginner-confirm").hidden = true;
  if (lastStatus?.entrypoint === "incoming" && incomingTargetStoppable(lastStatus) && ["greeting", "mock-ai", "human", "handoff-failed", "fault"].includes(lastStatus.state) && connected && !pending) {
    send("hangup");
  } else if (setupPhase === "prepared" && lastStatus?.entrypoint !== "incoming" &&
             lastStatus && !["idle", "ended", "fault"].includes(lastStatus.state) && connected) {
    // The setup preparation and the active mock are different operations.
    $("stop").onclick(); beginnerCancelRequested = false;
  } else if (setupPhase === "prepared" && !setupOwnsPreparation) {
    beginnerCancelRequested = false;
    beginnerError = "別の画面の準備はこの画面から中止できません。準備した画面で状態を確認してください。";
  } else if (setupToken && setupSocket?.readyState === WebSocket.OPEN &&
             (setupBusy || ["prepared", "starting", "running", "stopping"].includes(setupPhase))) {
    // Queue behind a pending prepare/start on the same owned socket. This
    // prevents a cancel click from being lost while setupBusy is true.
    try { setupBusy = true; setupSocket.send(JSON.stringify({action: "cancel", token: setupToken, nonce: setupRunNonce})); }
    catch (_) { setupBusy = false; beginnerCancelRequested = false; beginnerError = "中止要求を送れませんでした。接続と試験状態を確認してください。"; }
  } else if (connected && lastStatus && !["idle", "ended", "fault"].includes(lastStatus.state)) {
    $("stop").onclick(); beginnerCancelRequested = false;
  } else {
    beginnerCancelRequested = false; beginnerError = "中止要求を送れませんでした。接続と試験状態を確認してください。";
  }
  releaseCaller(); renderJourney();
};
$("beginner-mic").onclick = () => { if (!$("beginner-mic").disabled) { beginnerError = ""; prepareCaller(); } };
$("beginner-results").onclick = () => { $("beginner-result").hidden = false; renderJourney(); $("beginner-result").scrollIntoView(); };
$("beginner-result-collapse").onclick = () => {
  if ($("beginner-result-collapse").hidden || $("beginner-result").hidden) return;
  $("beginner-result").hidden = true;
  renderJourney();
  $("beginner-results").focus?.();
};
$("end-recheck").onclick = async () => {
  const expected = lastStatus?.binding && {...lastStatus.binding};
  if (!expected?.call_record_id || !Number.isSafeInteger(expected.connection_generation) || !expected.owner) {
    $("end-recheck-feedback").textContent = "対象を識別できません。接続先で終了を確認してください。";
    renderJourney();
    return;
  }
  $("end-recheck").disabled = true;
  $("end-recheck-feedback").textContent = "画面の状態を再確認しています。";
  try {
    const response = await fetch("/status", {cache: "no-store"});
    if (!response.ok) throw new Error("status unavailable");
    const status = await response.json(), actual = status?.binding;
    if (actual?.call_record_id !== expected.call_record_id ||
        actual?.connection_generation !== expected.connection_generation || actual?.owner !== expected.owner ||
        lastStatus?.binding?.call_record_id !== expected.call_record_id ||
        lastStatus?.binding?.connection_generation !== expected.connection_generation ||
        lastStatus?.binding?.owner !== expected.owner || !["ended", "fault"].includes(status?.state))
      throw new Error("different target or nonterminal observation");
    render(status);
    $("end-recheck-feedback").textContent = endObservationUnconfirmed(status) ?
      "終了は未確認のままです。画面の再読込だけでは終話を証明できません。切り離し後の通話先は再確認できないため、接続先で確認してください。" :
      "同じ対象の画面状態を更新しました。表示された終了状態を確認してください。";
  } catch (_) {
    $("end-recheck-feedback").textContent = "対象の状態を再確認できませんでした。終了したとは限りません。接続先を確認してください。";
  } finally { $("end-recheck").disabled = false; renderJourney(); }
};
$("result-copy").onclick = async () => {
  const identity = resultCopyIdentity;
  const text = ["表示中の受付内容", ...[["氏名", "name"], ["用件", "purpose"], ["折り返し先", "callback"]]
    .map(([label, name]) => `${label}: ${$("beginner-" + name).textContent}`)].join("\n");
  const feedback = $("result-copy-feedback");
  if (!navigator.clipboard?.writeText) {
    feedback.textContent = "コピー機能を利用できません。表示中の受付内容を控えてください。" + resultTranscriptCopyNotice();
    return;
  }
  try {
    await navigator.clipboard.writeText(text);
    if (identity === resultCopyIdentity) { feedback.textContent = "表示中の受付内容をコピーしました。会話文字は含まれず、履歴への保存とは別です。貼り付け先に注意してください。" + resultTranscriptCopyNotice(); $("result-copy").textContent = "表示中の受付内容をコピー"; }
  } catch (_) {
    if (identity === resultCopyIdentity) { feedback.textContent = "コピーできませんでした。表示中の受付内容を控えるか、再コピーしてください。会話文字はコピー対象ではありません。" + resultTranscriptCopyNotice(); $("result-copy").textContent = "受付内容を再コピー"; }
  }
};
$("beginner-history").onclick = () => { showWorkspace("history"); $("reception-history").scrollIntoView(); };
$("beginner-reset").onclick = () => { if (!$("beginner-reset").disabled) $("api-reset").onclick(); };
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
  if (event.action === "claim-personal-browser") personalBrowserAuthorized = event.ok === true;
  if (event.action === "prepare") setupOwnsPreparation = event.ok === true && event.phase === "prepared";
  else if (event.phase && event.phase !== "prepared") setupOwnsPreparation = false;
  setupBusy = false;
  if (event.action === "clear-transcript" && clearRequest) {
    if (event.ok && clearRequest.identity === transcriptIdentity) {
      transcriptMinimumRevision = Math.max(transcriptMinimumRevision, clearRequest.revision + 1);
      $("conversation-list").replaceChildren(); $("conversation-empty").hidden = false;
      message("会話文字の保持分を消去しました。受付項目は残ります。");
    } else if (!event.ok) message("会話文字の消去を確認できませんでした。通話と接続を確認してください。");
    clearRequest = null;
  }
  setupRender(event, event.ok !== false);
  if (event.type === "ready" && personalBrowserCapability)
    setupSend("claim-personal-browser", null, {capability: personalBrowserCapability});
  if (event.action === "prepare" && beginnerAutoStart) {
    beginnerAutoStart = false;
    if (event.ok && setupPhase === "prepared") {
      if (setupTestBackend && !$("api-start-test").disabled) $("api-start-test").onclick();
      else if (!setupTestBackend && !$("api-start").disabled) $("api-start").onclick();
    } else if (!event.ok) $("api-private-proxy").checked = false;
  }
  if (event.action === "cancel") {
    beginnerCancelRequested = false; beginnerCancelled = event.ok === true;
    if (!event.ok) beginnerError = "中止を確認できませんでした。接続と試験状態を確認してください。";
  }
  if (event.action === "reset" && event.ok) { $("beginner-result").hidden = true; beginnerCancelled = false; beginnerError = ""; }
  wizardAfterSetup(event);
  renderJourney();
  if (lastStatus) renderConversation(lastStatus);
};
setupSocket.onclose = () => { $("customer-key-feedback").textContent = "設定との接続が切れました。保存状態を確認できません。"; personalBrowserAuthorized = false; personalBrowserCapability = null; setupToken = null; setupPreparationNonce = null; setupOwnsPreparation = false; pendingProxySelection = false; setupBusy = false; beginnerAutoStart = false; beginnerCancelRequested = false; wizard = null; $("wizard-key").value = ""; $("api-key").value = ""; $("sip-password").value = ""; $("phone-audio").checked = $("phone-cost").checked = false; $("api-external-cost-confirmed").checked = $("api-private-proxy").checked = false; releaseCaller(); setupRender({phase: setupPhase}); $("api-status").textContent = "設定接続が切断されました。準備中のキーは破棄されます。実行中なら再読込して終了を確認してください。"; };
setInterval(() => { if (!setupBusy) setupSend("status"); }, 1000);
control = new WebSocket(`ws://${location.host}/control`);
control.onopen = () => { connected = true; $("connection").textContent = "画面接続済み"; };
control.onmessage = ({data}) => {
  const event = JSON.parse(data);
  if (event.type === "status") render(event);
  if (event.type === "result") {
    pending = false;
    if (beginnerCancelRequested) { beginnerCancelRequested = false; if (!event.ok) beginnerError = "終話を確認できませんでした。試験状態を確認してください。"; }
    if (!event.ok && event.retry === "backend-busy" && pendingAction?.action === "proxy-send") {
      // The reception backend is still working; resend the same text shortly.
      const retry = proxyBusyRetry?.text === pendingAction.text ? proxyBusyRetry :
        {text: pendingAction.text, deadline: Date.now() + 30000};
      proxyBusyRetry = Date.now() < retry.deadline ? retry : null;
      if (proxyBusyRetry) {
        message("AIが受付内容を整理中です。終わりしだい、入力した指示を自動で送ります。");
        setTimeout(() => {
          if (proxyBusyRetry === retry && $("private-proxy-input").value === retry.text) $("private-proxy-send").onclick();
        }, 1000);
      } else error("AIの受付処理が続いているため送れませんでした。入力は残っています。もう一度送ってください。");
    } else if (!event.ok) { proxyBusyRetry = null; error(event.error); }
    else {
      proxyBusyRetry = null;
      const binding = lastStatus?.binding, actionBinding = pendingAction?.binding;
      if (pendingAction?.action === "proxy-stage" && actionBinding &&
          binding?.call_record_id === actionBinding.call_record_id &&
          binding?.connection_generation === actionBinding.connection_generation &&
          binding?.owner === "ai" && actionBinding.owner === "ai" &&
          Number.isSafeInteger(pendingAction.revision) && typeof pendingAction.text === "string") {
        stagedProxy = {identity: privateProxyIdentity(lastStatus), revision: pendingAction.revision + 1, text: pendingAction.text};
      }
      if (["proxy-send", "proxy-stage", "proxy-cancel"].includes(pendingAction?.action) && actionBinding &&
          binding?.call_record_id === actionBinding.call_record_id && binding?.connection_generation === actionBinding.connection_generation &&
          binding?.owner === actionBinding.owner && $("private-proxy-input").value === pendingAction.text) $("private-proxy-input").value = "";
      message("操作を受け付けました。実際の発話や聴取とは別に状態を確認できます。");
    }
    pendingAction = null; render(lastStatus);
  }
};
control.onclose = () => {
  connected = false; pending = false; stagedProxy = null; pendingProxySelection = false; $("connection").textContent = "画面接続切断";
  ++serverHistoryRequest; historyNeedsRefresh = true; serverHistoryState = "接続切断・表示中は前回読めた内容です";
  render(lastStatus); updateReceptionHistory(); releaseAudio(); releaseCaller();
};
window.addEventListener("pagehide", () => { $("api-key").value = ""; $("sip-password").value = ""; $("private-proxy-input").value = ""; setupSocket.close(); releaseAudio(); releaseListen(); control.close(); });
