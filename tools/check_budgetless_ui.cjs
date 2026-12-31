"use strict";

// Exercise the real script against IDs from the real document, without a
// browser, network, API, microphone, or application-private data.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const startedAt = process.hrtime.bigint();
const root = path.resolve(__dirname, "..");
const html = fs.readFileSync(path.join(root, "web", "index.html"), "utf8");
const script = fs.readFileSync(path.join(root, "web", "app.js"), "utf8");
const css = fs.readFileSync(path.join(root, "web", "style.css"), "utf8");

// A failed phone reception never ends the call: the screen says it is still
// connected, also while the worker is still being released.
{
  const part = name => {
    const start = script.indexOf(`\nfunction ${name}(`), end = script.indexOf("\n}\n", start);
    assert(start >= 0 && end > start, name);
    return script.slice(start, end + 3);
  };
  const context = vm.createContext({Object, setupPhase: "stopping", setupResult: null, setupToken: "t", setupFailure: false,
    phoneNormal: () => true, fixedSelected: () => false, fixedLine: null, phoneCall: null, phoneLastCall: null, phoneWaiting: false, phoneRouteCan: null,
    phoneLastSkip: null, phoneHangup: {result: "left-connected", recorded: null}});
  vm.runInContext(part("phoneHangupText") + part("phonePairingView") + part("phoneStatusView"), context);
  const shown = vm.runInContext("phoneStatusView()", context);
  assert.equal(shown.title, "通話がつながったままです");
  assert.match(shown.next, /DenwaMateは電話を切りません/);
  context.phoneHangup = {result: "state-unknown", recorded: null};
  assert.equal(vm.runInContext("phoneStatusView().title", context), "通話がつながったままの可能性があります");
  assert.match(vm.runInContext("phoneHangupText('state-unknown')[1]", context), /DenwaMateは電話を切りません/);
  context.phoneHangup = null;
  assert.equal(vm.runInContext("phoneStatusView().title", context), "停止を確認しています");
  console.log("PASS: a failed phone reception says the call is still connected.");
}

// v0.3.0 fixed line: a call kept after the AI stopped and a call on the house
// phone are named as such, with the person's next step.
{
  const part = name => {
    const start = script.indexOf(`\nfunction ${name}(`), end = script.indexOf("\n}\n", start);
    assert(start >= 0 && end > start, name);
    return script.slice(start, end + 3);
  };
  const fixedLine = {active: true, status: {state: "hold"}, call: {state: "idle", available: true, hold: true}};
  const context = vm.createContext({Object, setupPhase: "running", setupResult: null, setupToken: "t", setupFailure: false,
    phoneNormal: () => true, fixedSelected: () => true, fixedLine, phoneCall: null, phoneLastCall: null,
    phoneWaiting: false, phoneRouteCan: null, phoneLastSkip: null, phoneHangup: null});
  vm.runInContext(part("phoneHangupText") + part("phonePairingView") + part("phoneStatusView"), context);
  let shown = vm.runInContext("phoneStatusView()", context);
  assert.equal(shown.title, "AIが止まりました（電話はつながったままです）");
  assert.match(shown.next, /受話器に回す/);
  assert.match(shown.next, /電話を切る/);
  fixedLine.status.state = "handset";
  assert.equal(vm.runInContext("phoneStatusView().title", context), "受話器で通話中です");
  fixedLine.status.state = "call"; fixedLine.call = {state: "calling", available: true, hold: false};
  assert.equal(vm.runInContext("phoneStatusView().title", context), "受話器を呼び出しています");
  console.log("PASS: fixed line names a kept call, a ringing house phone and a house-phone call.");
}

// v0.3.4: the worker ended because Windows has no phone, or several, for it. The
// screen says so with the steps, without the alarming "end not confirmed".
// The headset registration is called outdated only when the server found it so.
{
  const part = name => {
    const start = script.indexOf(`\nfunction ${name}(`), end = script.indexOf("\n}\n", start);
    assert(start >= 0 && end > start, name);
    return script.slice(start, end + 3);
  };
  const failed = {reason: "cleanup-unconfirmed", finalization: "unconfirmed", connection_attempts: 0};
  const context = vm.createContext({Object, Number, setupPhase: "finished", setupResult: {...failed, phone_candidates: 0},
    setupToken: "t", setupFailure: false, phoneNormal: () => true, fixedSelected: () => false, fixedLine: null,
    phoneCall: null, phoneLastCall: null, phoneWaiting: false, phoneRouteCan: null, phoneLastSkip: null, phoneHangup: null,
    phoneSessionError: null, phoneLastMedia: null, phoneLastAudio: null, phoneLastOutcome: null,
    phoneAudioText: () => "", liveErrorText: () => "", phoneMediaText: () => "", phoneTraceLabel: name => name,
    $: () => ({textContent: ""})});
  vm.runInContext(part("phoneHangupText") + part("phonePairingView") + part("phoneStatusView") + part("headsetOutdatedText"), context);
  const view = () => vm.runInContext("phoneStatusView()", context);
  assert.equal(view().title, "スマホがこのPCとペアリングされていません");
  for (const step of [/古い登録を削除/, /デバイスの追加/, /番号が同じか/, /「通話」をオン/, /準備の画面に戻る/]) assert.match(view().next, step);
  assert.match(view().detail, /電話には出ていません/);
  assert.doesNotMatch(view().next + view().detail, /確認できません|未確認/);
  context.setupResult = {...failed, phone_candidates: 2};
  assert.equal(view().title, "電話に使えるスマホが2台つながっています");
  assert.match(view().next, /1台にしてください/);
  // One phone, an unclear answer, or another phase: the earlier views stay.
  for (const result of [{...failed, phone_candidates: 1}, failed]) {
    context.setupResult = result;
    assert.equal(view().title, "終了状態を確認できません");
  }
  context.setupResult = {...failed, phone_candidates: 0}; context.setupPhase = "stopping";
  assert.equal(view().title, "停止を確認しています");
  for (const [state, expected] of [["available", /「ヘッドホンを登録し直す」を押す/], ["requested", /Windowsに出た/],
    ["standby", /待受を止めると/], ["menu", /タスクトレイ/]]) {
    context.state = state;
    const text = vm.runInContext("headsetOutdatedText(state)", context);
    assert.match(text, /^ヘッドホンの登録が古くなっています。/); assert.match(text, expected);
  }
  context.state = null;
  assert.equal(vm.runInContext("headsetOutdatedText(state)", context), "");
  console.log("PASS: a missing or second phone and an outdated headset registration are explained with the next step.");
}

// 12/07 real call: the call ended and was saved, but this PC could not confirm
// every cleanup step. That is an ordinary end for the person; the facts that
// could not be confirmed stay in the details, with where the caller's audio went.
{
  const part = name => {
    const start = script.indexOf(`\nfunction ${name}(`), end = script.indexOf("\n}\n", start);
    assert(start >= 0 && end > start, name);
    return script.slice(start, end + 3);
  };
  const audio = {version: 1,
    worker: {stream_ms: 84330, samples: 1242240, reads: 2588, read_gap_max_ms: 70, read_late: 2, frames_sent: 3882,
      frames_refused: 0, frame_age_max_ms: 62, output_played: 4100, output_expired: 0},
    wsl: {received: 3882, sent: 2298, stale: 1581, future: 0, early: 0, repeat: 3, age_max_ms: 420, aged_100ms: 2000,
      loop_gap_max_ms: 300}};
  const elements = {"api-status": {textContent: "fixture-api-status"}};
  const context = vm.createContext({Object, Math, Number, setupPhase: "finished", setupToken: "t", setupFailure: false,
    setupResult: {reason: "cleanup-unconfirmed", finalization: "unconfirmed", channel_end_confirmed: true,
      owned_pbx_stopped: true, history_saved: true, phone_call_ended: true},
    phoneNormal: () => true, fixedSelected: () => false, fixedLine: null, phoneCall: null, phoneLastCall: null, phoneWaiting: false, phoneRouteCan: null,
    phoneLastSkip: null, phoneHangup: null, phoneSessionError: null, phoneLastMedia: null, phoneLastAudio: audio,
    phoneLastOutcome: {media_step: "stream", media_status: "authorization-stopped", media_error: 1223, elapsed_ms: 88828,
      reads: 2588, writes: 2406, samples: 1242240, seen: 3},
    $: id => elements[id]});
  vm.runInContext(part("phoneHangupText") + part("phoneAudioText") + part("liveErrorText") + part("phoneMediaText") +
    part("phoneTraceLabel") + part("phonePairingView") + part("phoneStatusView"), context);
  const shown = vm.runInContext("phoneStatusView()", context);
  assert.equal(shown.title, "通話は終了しました");
  assert.equal(shown.warning, false);
  assert.match(shown.next, /受付内容は受付履歴に保存しました。/);
  assert.match(shown.detail, /確認できなかったこと：このPCでの後片付け/);
  assert.match(shown.detail, /スマホ側の通話の終了（携帯電話網）/);
  assert.match(shown.detail, /Windowsは通話の終了を確認しています。/);
  assert.match(shown.detail, /抜けた割合の目安：Bluetooth→通話worker 8%・通話worker 0%・通話worker→WSL 0%・WSL→受付 41%/);
  assert.match(shown.detail, /WSLで受信：3882・受付へ転送 2298・遅れて破棄 1581・時刻不整合 0・重複 3/);
  assert.match(shown.detail, /WSLの読み取りの空き 最大300ms/);
  // The person cannot hear the far side: the AI's voice played to the phone comes first.
  assert.match(shown.detail, /相手の声の受け取り（このPC内・20msフレーム）\nAIの声：再生 82\.0秒／破棄 0\.0秒（相手に届いた割合 100%）\n抜けた割合の目安/);
  assert.doesNotMatch(shown.detail, /届いていない可能性/);
  // Without a saved history record or a confirmed channel end, the end stays unknown.
  context.setupResult = {...context.setupResult, history_saved: false};
  let unknown = vm.runInContext("phoneStatusView()", context);
  assert.equal(unknown.title, "終了状態を確認できません");
  assert.equal(unknown.warning, true);
  context.setupResult = {...context.setupResult, history_saved: true, channel_end_confirmed: false};
  unknown = vm.runInContext("phoneStatusView()", context);
  assert.equal(unknown.title, "終了状態を確認できません");
  // A stop by the person can leave the phone call connected: Windows did not see it end.
  context.setupResult = {...context.setupResult, channel_end_confirmed: true, phone_call_ended: false};
  unknown = vm.runInContext("phoneStatusView()", context);
  assert.equal(unknown.title, "終了状態を確認できません");
  assert.equal(unknown.warning, true);
  // An ordinary confirmed end keeps its title and shows the audio counts too.
  context.setupResult = {reason: "channel-ended", finalization: "closed", channel_end_confirmed: true, history_saved: true};
  const closed = vm.runInContext("phoneStatusView()", context);
  assert.equal(closed.title, "受付処理が終了しました");
  assert.match(closed.detail, /相手の声の受け取り（このPC内・20msフレーム）/);
  // The AI connection's errors: the one that stopped the reception (v0.2.15
  // records only its class) and those the call went on after.
  const live_receive = {branch: "server_error", server_code: "other", client_command: "response.create", state: "active",
    delegation_mode: "responses", audio_enabled: true, audio_gated: false, pending_count: 0, client_reference: "matched"};
  context.setupResult = {...context.setupResult, media_diagnostic: {first_error: {live_receive}}};
  assert.match(vm.runInContext("phoneStatusView()", context).detail,
    /受付を止めたAI接続のエラー（response\.create への応答）：分類 other（種類・内容は記録されていません）/);
  context.setupResult = {...context.setupResult, media_diagnostic: {first_error: {live_receive: {...live_receive,
    server_error: {type: "invalid_request_error", code: "insufficient_quota", message: null}}}}};
  assert.match(vm.runInContext("phoneStatusView()", context).detail,
    /受付を止めたAI接続のエラー（response\.create への応答）：種類 invalid_request_error・コード insufficient_quota\n/);
  context.setupResult = {...context.setupResult, media_diagnostic: {first_error: null, live_errors: [{client_command: "response.create",
    type: "invalid_request_error", code: "conversation_already_has_active_response",
    message: "Conversation already has an active response"}]}};
  assert.match(vm.runInContext("phoneStatusView()", context).detail,
    /通話を続けたAI接続のエラー（response\.create への応答）：種類 invalid_request_error・コード conversation_already_has_active_response・内容 Conversation already has an active response/);
  // v0.2.17: an uncorrelated error is not tied to a command; a lost connection was replaced.
  context.setupResult = {...context.setupResult, media_diagnostic: {first_error: null,
    live_recovery: {cause: "live-receive", result: "reconnected"},
    live_errors: [{branch: "server_error", client_command: "unknown", type: "invalid_request_error",
      code: "invalid_request_error", message: "Responses handoff incomplete."},
      {branch: "backend_response_failed", client_command: "unknown", type: null, code: null, message: null}]}};
  const recovered = vm.runInContext("phoneStatusView()", context).detail;
  assert.match(recovered, /AIとの接続が使えなくなったため（受信できなくなった）、自動で接続し直して応対を続けました。/);
  assert.match(recovered, /通話を続けたAI接続のエラー（AI接続のエラー・こちらの送信への応答ではない）：種類 invalid_request_error・コード invalid_request_error・内容 Responses handoff incomplete\./);
  assert.match(recovered, /通話を続けたAI接続のエラー（受付整理の処理が失敗・こちらの送信への応答ではない）：種類・コードの記録なし/);
  context.setupResult = {...context.setupResult, media_diagnostic: {first_error: null,
    live_recovery: {cause: "live-closed-active", result: "failed"}}};
  assert.match(vm.runInContext("phoneStatusView()", context).detail,
    /AIとの接続が使えなくなり（AI側のセッションが終了した）、自動の接続し直しにも失敗しました。/);
  console.log("PASS: an ended, saved call is not reported as an unknown end; caller-audio counts are shown.");
}

class Element {
  constructor(tag, attributes = "") {
    this.tagName = tag.toUpperCase();
    this.value = (attributes.match(/\bvalue="([^"]*)"/) || [,""])[1];
    this.type = (attributes.match(/\btype="([^"]*)"/) || [,""])[1];
    this.checked = /\bchecked\b/.test(attributes);
    this.disabled = /\bdisabled\b/.test(attributes);
    this.hidden = /\bhidden\b/.test(attributes);
    this.dataset = {};
    this.style = {};
    const classes = new Set();
    this.classList = {toggle(name, force) { (force ?? !classes.has(name)) ? classes.add(name) : classes.delete(name); },
      add(name) { classes.add(name); }, remove(name) { classes.delete(name); }, contains(name) { return classes.has(name); }};
    this.listeners = {};
    this.textContent = "";
  }
  addEventListener(name, callback) { this.listeners[name] = callback; }
  dispatch(name) { if (this.listeners[name]) this.listeners[name]({target: this}); }
  click() { if (!this.disabled && this.onclick) this.onclick(); }
  replaceChildren() {}
  append() {}
  setAttribute() {}
  getAttribute() { return ""; }
  scrollIntoView() {}
  closest() { return this; }
  querySelector() { return new Element("summary"); }
}
function createFixtureDocument() {
  const elements = new Map();
  for (const match of html.matchAll(/<([a-z][\w-]*)\b([^>]*\bid="([^"]+)"[^>]*)>/gi)) {
    assert(!elements.has(match[3]), `duplicate id: ${match[3]}`);
    elements.set(match[3], new Element(match[1], match[2]));
  }
  for (const match of html.matchAll(/<select\b[^>]*\bid="([^"]+)"[^>]*>([\s\S]*?)<\/select>/gi)) {
    const options = [...match[2].matchAll(/<option\b([^>]*)>/gi)];
    const choice = options.find(option => /\bselected\b/.test(option[1])) || options[0];
    if (choice) elements.get(match[1]).value = (choice[1].match(/\bvalue="([^"]*)"/) || [,""])[1];
  }
  return {elements, document: {
    body: {dataset: {}},
    getElementById: id => elements.get(id) || null,
    querySelectorAll: () => [],
    querySelector: () => null,
    createElement: tag => new Element(tag),
  }};
}
const {elements, document} = createFixtureDocument();
class Socket {
  static OPEN = 1;
  static instances = [];
  constructor(url) { this.url = url; this.readyState = Socket.OPEN; this.sent = []; Socket.instances.push(this); }
  send(value) { this.sent.push(JSON.parse(value)); }
  close() { this.readyState = 3; if (this.onclose) this.onclose(); }
  receive(event) { this.onmessage({data: JSON.stringify(event)}); }
}
let microphoneRequests = 0;
const context = {
  document,
  window: {addEventListener() {}},
  location: {host: "127.0.0.1:8765"},
  WebSocket: Socket,
  Option: class extends Element { constructor(text, value) { super("option"); this.textContent = text; this.value = value; } },
  setInterval() {},
  setTimeout() {},
  localStorage: {getItem() { return null; }},
  navigator: {mediaDevices: {getUserMedia() { microphoneRequests++; throw new Error("unexpected microphone"); }}},
  console,
};
vm.runInNewContext(script, context, {filename: "app.js", timeout: 5000});
assert.equal(vm.runInNewContext("setupBudget = {mode:'external-self-confirmation'}; Date.now = () => Date.parse('2026-11-16T14:59:58Z'); beginnerPriceState()", context), "valid");
assert.equal(vm.runInNewContext("Date.now = () => Date.parse('2026-11-16T14:59:59Z'); beginnerPriceState()", context), "expired");
assert.equal(vm.runInNewContext("Date.now = () => NaN; beginnerPriceState()", context), "unknown");
vm.runInNewContext("Date.now = () => Date.parse('2026-11-16T14:00:00Z')", context);
const $ = id => { assert(elements.has(id), `missing required element: ${id}`); return elements.get(id); };
assert(![...elements.keys()].some(id => id === "api-budget" || id.startsWith("budget-")));
assert(!html.includes("API利用額を照合する"));
assert.match(html, /このPCで会話する/);
assert.match(html, /このPCのマイクで相手役として話し/);
assert.match(html, /音声や受付処理は有料.*料金はアプリ外で管理/);
assert.match(html, /今回の接続に同意します/);
assert.match(html, /アプリは金額超過を検出せず/);
assert.doesNotMatch(html, /2026年11月16日23時59分59秒（日本時間）/);
// Phone reception exists now: the setup wizard states its consent, destination and
// separate charge instead of the retired "not ready yet" note.
assert.doesNotMatch(html, /実電話の接続・着信受付はまだ準備中/);
assert.match(html, /電話専用の同意.*本人が出なかった着信だけ.*音声の送り先.*別にかかる料金/s);
assert.match(html, /相手に届けることと、別に料金がかかること（通話中に文字で代弁を頼んだときの送信と料金を含む）に同意します/);
assert.match(html, /保存された結果は履歴で見られます/);
assert.match(html, /開始前に利用条件と費用を確認/);
assert.match(html, /マイク音声はOpenAIのLiveへ.*受付処理に必要な会話文字はResponsesへ送信/);
assert.match(html, /有人交代後の会話は記録されません/);
assert(html.indexOf('id="call-panel"') < html.indexOf('class="conversation-and-intake"') &&
  html.indexOf('class="conversation-and-intake"') < html.indexOf('id="private-proxy"') &&
  html.indexOf('id="private-proxy"') < html.indexOf('id="conversation"'),
  "private controls must remain beside conversation, inside the call panel, not in settings");
const privatePanel = html.match(/<section id="private-proxy"[\s\S]*?<\/section>/)[0];
// v0.2.18: shown in the panel before anything is sent, every call.
assert.match(privatePanel, /id="private-proxy-cost"[^>]*>送ると、この内容と必要な会話文字がOpenAI（Responses）へ送られ、別に料金がかかります/);
assert.match(privatePanel, /本人からAIへの非公開メモ[\s\S]*相手に伝えたいこと・伝えないでほしいこと[\s\S]*指示を送る[\s\S]*指示を取り消す/);
for (const retired of ["wizard-proxy", "beginner-proxy\"", "phone-proxy\"", "次の1通話"]) assert(!html.includes(retired), retired);
assert.match(privatePanel, /本人の原文は通話中のAIに渡さず/);
assert.match(privatePanel, /未送出.*送信済み処理の取消は確認できず.*送出済み音声は取り消せません/);
assert.doesNotMatch(privatePanel, /試作|観測用接続/);
assert.match(html, /合計最大4回/);
assert.match(html, /観測用接続を1本追加/);
const privateGuidance = html.match(/<p class="small">([^<]*合計最大4回[^<]*)<\/p>/);
assert(privateGuidance, "private instruction guidance must be present");
assert.match(privateGuidance[1], /通常のブラウザ通話では指示の解釈・発言案と音声の審査に試験用の回数上限を設けません。/);
assert.match(privateGuidance[1], /旧単回試験ではこれらは合計最大4回です。/);
for (const notice of ["65,536バイト", "1,024 token", "観測用接続を1本追加", "追加費用", "明示許可", "実APIでの復帰は未検証"]) {
  assert(privateGuidance[1].includes(notice), `missing private instruction notice: ${notice}`);
}
// This text is shown for every source, so scope each statement to its source.
const sourceGuidance = html.match(/<select id="api-source">[\s\S]*?<\/select><\/label>\s*<fieldset id="phone-permission"[\s\S]*?<\/fieldset>\s*<p class="small">([^<]+)<\/p>/);
assert(sourceGuidance, "source guidance must follow the source selector");
assert.match(sourceGuidance[1], /^「電話なしの日本語音声試験（固定録音）」を選んだ場合は、/);
assert.match(sourceGuidance[1], /この固定録音では外線・電話機・マイクは使いません。/);
assert.match(sourceGuidance[1], /ブラウザの発信者マイクを選んだ場合、マイクの取得は選択とは別の明示操作です。/);
for (const id of ["api-check", "api-start", "api-cancel", "stop", "hangup", "caller-microphone",
                  "history-refresh", "history-list", "conversation-list", "clear-transcript"]) $(id);
assert.equal($("api-model").value, "gpt-live-1.1");
assert.equal($("api-voice").value, "harema");
assert.equal($("api-backend").value, "responses");
assert.equal($("api-backend-model").value, "gpt-6-luna");
assert.equal(vm.runInNewContext(`customerFieldLabel("確認待ち: 架空", {origin:"ai", quote_alignment:"unverified"})`, context), "AI候補・未確認: 架空");
assert.equal(vm.runInNewContext(`customerFieldLabel("確認済み: 架空", {origin:"ai"})`, context), "相手が確認済み: 架空");
assert.equal(vm.runInNewContext(`customerFieldLabel("辞退", {})`, context), "辞退");
assert.equal(vm.runInNewContext(`customerFieldLabel("未取得", {})`, context), "未取得");

const setup = Socket.instances.find(socket => socket.url.endsWith("/setup"));
assert(setup);
setup.receive({type: "ready", token: "fixture", phase: "idle", key_state: "not_saved",
  test_backend: false, budget: {mode: "external-self-confirmation", allowed: true, reason: "external_confirmation"}});

$("api-key").value = "fictional-key";
$("api-key").dispatch("input"); $("api-save-key").click();
assert.equal(setup.sent.at(-1).action, "save-key");
assert.equal($("api-key").value, "");
setup.receive({type:"setup",action:"save-key",ok:false,phase:"idle",key_state:"not_saved"});
assert.match($("customer-key-feedback").textContent, /保存できません.*再入力して保存を再試行.*入力したキーで開始.*保存状態/);
setup.receive({type:"setup",action:"save-key",ok:true,phase:"idle",key_state:"saved"});
assert.match($("customer-key-feedback").textContent, /保存を受け付けました/);
assert.equal($("customer-key-edit").open, false, "saved keys do not show an input by default");
$("api-delete-key").click();
assert.equal(setup.sent.at(-1).action, "delete-key");
setup.receive({type:"setup",action:"delete-key",ok:false,phase:"idle",key_state:"saved"});
assert.match($("customer-key-feedback").textContent, /削除できません.*保存状態.*削除を再試行/);
setup.receive({type:"setup",action:"delete-key",ok:true,phase:"idle",key_state:"not_saved"});
assert.match($("beginner-call-conditions").textContent, /会話300秒・usage420秒/);
assert.doesNotMatch($("beginner-call-conditions").textContent, /上限を設けません/);
assert.match($("beginner-cost-text").textContent, /他チャット分を含む.*不明分を0とせず累積30 USD以内/);
assert.match($("api-cost-text").textContent, /過去の費用.*累積30 USD以内/);
assert.equal($("api-mode").value, "mock");
assert.equal($("api-start").disabled, true);
assert.match($("api-start-reason").textContent, /模擬.*実API試験を設定/);
$("api-mode").value = "live";
$("api-mode").onchange();
const beforeSourceSelection = setup.sent.length;
$("api-source").value = "phone-free";
$("api-source").onchange();
$("api-source").value = "browser-pcm";
$("api-source").onchange();
$("api-model").value = "gpt-live-1"; // The legacy confirmation grant uses its original model.
assert.equal(setup.sent.length, beforeSourceSelection, "choosing a source must not prepare or start");
assert.equal(microphoneRequests, 0, "choosing a source must not request the microphone");
assert.equal($("api-check").disabled, true);
assert.equal($("api-start").disabled, true);
assert.match($("api-check-reason").textContent, /利用キー/);
assert.match($("api-start-reason").textContent, /必要.*設定を確認（通信なし）/);
setup.receive({type: "setup", action: "status", ok: true, phase: "idle",
  budget: {mode: "external-self-confirmation", allowed: false, reason: "pending"}});
assert.match($("api-start-reason").textContent, /終了が未確認.*開始できません/);
assert.equal($("api-start").disabled, true);
setup.receive({type: "setup", action: "status", ok: true, phase: "idle",
  budget: {mode: "external-self-confirmation", allowed: false, reason: "already_used"}});
assert.match($("api-start-reason").textContent, /単回枠は使用済み.*キーを再入力しても解除されません/);
assert.doesNotMatch($("api-start-reason").textContent, /入力がそろい/);
assert.equal($("api-start").disabled, true);
setup.receive({type: "setup", action: "status", ok: true, phase: "idle",
  budget: {mode: "external-self-confirmation", allowed: true, reason: "external_confirmation"}});
$("api-key").value = "synthetic-key";
for (const id of ["api-spec", "api-live-consent", "api-backend-consent", "api-external-consent"]) $(id).checked = true;
$("api-key").dispatch("input");
assert.equal($("api-external-confirmation").hidden, false);
assert.equal($("api-external-cost-confirmed").checked, false);
assert.equal($("api-check").disabled, true);
const beforeConfirmation = setup.sent.length;
$("api-check").click();
assert.equal(setup.sent.length, beforeConfirmation);
$("api-external-cost-confirmed").checked = true;
$("api-external-cost-confirmed").dispatch("input");
assert.equal($("api-check").disabled, false);
assert.equal($("api-start").disabled, true);
assert.match($("api-start-reason").textContent, /入力.*そろい.*設定を確認（通信なし）/);
$("api-start").click();
assert.equal(setup.sent.filter(message => message.action === "start").length, 0);
assert.equal(microphoneRequests, 0);
$("api-private-proxy").checked = true; // Explicit detailed-mode opt-in remains available.
$("api-check").click();
assert.match($("api-start-reason").textContent, /処理中.*待/);
$("api-start").click();
assert.equal(setup.sent.filter(message => message.action === "start").length, 0);
assert.equal(microphoneRequests, 0);
const prepare = setup.sent.at(-1);
assert.equal(prepare.action, "prepare");
assert.deepEqual([prepare.settings.model, prepare.settings.voice, prepare.settings.backend_model],
  ["gpt-live-1", "harema", "gpt-6-luna"]);
assert.equal(prepare.settings.browser_audio, true);
assert.equal(prepare.settings.external_audio_consent, true);
assert.equal(prepare.settings.budget_mode, "external-self-confirmation");
assert.equal(prepare.settings.external_cost_confirmed, true);
assert.equal(prepare.settings.private_proxy, true);
assert.equal($("api-key").value, "");
setup.receive({type: "setup", action: "prepare", ok: true, phase: "prepared",
  budget: {allowed: false, reason: "unreconciled"}});
assert.equal($("api-start").disabled, true);
assert.match($("api-start-reason").textContent, /開始条件を確認できない/);
setup.receive({type: "setup", action: "status", ok: true, phase: "prepared",
  budget: {mode: "external-self-confirmation", allowed: true, reason: "external_confirmation"}});
assert.equal($("api-start").disabled, true); // A different socket has no preparation nonce.
assert.match($("api-start-reason").textContent, /この画面の準備を確認できない/);
setup.receive({type: "setup", action: "status", ok: true, phase: "prepared", preparation_nonce: "fixture-nonce",
  budget: {mode: "external-self-confirmation", allowed: true, reason: "external_confirmation"}});
assert.equal($("api-start").disabled, false);
assert.match($("api-start-reason").textContent, /開始ボタンを押すまで接続しません/);
setup.receive({type: "setup", action: "status", ok: true, phase: "prepared",
  preparation_nonce: "fixture-nonce", budget: {mode: "external-self-confirmation", allowed: false, reason: "pending"}});
assert.equal($("api-start").disabled, true);
assert.match($("api-start-reason").textContent, /終了が未確認.*開始できません/);
setup.receive({type: "setup", action: "status", ok: true, phase: "prepared",
  preparation_nonce: "fixture-nonce", budget: {mode: "external-self-confirmation", allowed: true, reason: "external_confirmation"}});
assert.equal($("api-start").disabled, false);
$("api-start").click(); // Socket is a local fake; no API or microphone is used.
assert.equal(setup.sent.at(-1).action, "start");
assert.equal(setup.sent.at(-1).nonce, "fixture-nonce");
assert.equal(microphoneRequests, 0);

// Reproduce the beginner entrypoint with a synthetic pre-expiry clock and a
// client-owned detailed-mode choice left selected before the beginner click.
vm.runInNewContext("Date.now = () => Date.parse('2026-11-16T14:00:00Z')", context);
setup.receive({type: "setup", action: "cancel", ok: true, phase: "idle", key_state: "saved",
  test_backend: false, budget: {allowed: false, reason: "unreconciled"}});
const control = Socket.instances.find(socket => socket.url.endsWith("/control"));
control.onopen();
const idleStatus = {type:"status", state:"idle", entrypoint:"mock", incoming_mode:"mock",
  human:{ready:false,mode:"synthetic",to_browser:0,from_browser:0,played_frames:0},
  fields:{name:"未取得",purpose:"未取得",callback:"未取得"},handoff:"未要求",ai:"fixture",events:[],
  binding:null,summary:null,asterisk:false,rust:false,ai_packets:0};

// Real app.js: ordinary calls do not inherit experiment timing or response stops.
// The socket and microphone are fakes, so none of these form edits can make a call.
function technicalChoiceFixture(testBackend) {
  const fixture = createFixtureDocument(), firstSocket = Socket.instances.length;
  let microphoneRequests = 0;
  const page = {...context, document:fixture.document, window:{addEventListener() {}},
    navigator:{mediaDevices:{getUserMedia() { microphoneRequests++; throw new Error("unexpected microphone"); }}}};
  vm.runInNewContext(script, page, {filename:"app-technical-choice-fixture.js", timeout:5000});
  const sockets = Socket.instances.slice(firstSocket);
  const setupPage = sockets.find(socket => socket.url.endsWith("/setup"));
  const el = id => fixture.elements.get(id);
  setupPage.receive({type:"ready",token:"technical-fixture",phase:"idle",key_state:"saved",test_backend:testBackend});
  return {el, setupPage, requests:() => microphoneRequests};
}
function setShortChoice(el) {
  el("api-technical-short").checked = true;
  el("api-technical-short").dispatch("input"); el("api-technical-short").onchange();
  el("api-managed-stop").checked = true; el("api-managed-stop").dispatch("input");
}
function selectBrowserLive(el) {
  el("api-mode").value = "live"; el("api-mode").onchange();
  el("api-source").value = "browser-pcm"; el("api-source").onchange();
}
{
  const {el, setupPage, requests} = technicalChoiceFixture(false);
  selectBrowserLive(el);
  assert.equal(el("api-technical-short").disabled, true);
  assert.equal(el("api-managed-stop").disabled, true);
  assert.equal(el("api-technical-short").checked, false);
  assert.equal(el("api-managed-stop").checked, false);
  assert.equal(el("api-private-proxy").checked, false);
  assert.equal(el("api-technical-unavailable").hidden, false);
  assert.match(html, /通常のブラウザ通話では試験用の短時間設定・観測回数停止を使いません/);
  assert.equal(setupPage.sent.length, 0);
  assert.equal(requests(), 0);
}
{
  const {el, setupPage, requests} = technicalChoiceFixture(true);
  selectBrowserLive(el);
  const consentIds = ["api-private-proxy", "api-spec", "api-live-consent", "api-backend-consent",
    "api-external-consent", "api-external-cost-confirmed"];
  for (const id of consentIds) el(id).checked = true;
  el("api-elapsed").value = "275"; el("api-elapsed").dispatch("input");
  el("api-usage").value = "350"; el("api-usage").dispatch("input");
  setShortChoice(el);
  assert.equal(el("api-technical-short").disabled, false);
  assert.equal(el("api-managed-stop").disabled, false);
  assert.equal(el("api-technical-unavailable").hidden, true);
  assert.deepEqual([el("api-elapsed").value, el("api-usage").value], ["120", "120"]);
  setupPage.receive({type:"setup",action:"status",phase:"idle",test_backend:false});
  assert.equal(el("api-technical-short").checked, false);
  assert.equal(el("api-managed-stop").checked, false);
  assert.equal(el("api-technical-short").disabled, true);
  assert.deepEqual([el("api-elapsed").value, el("api-usage").value], ["0", "0"]);
  assert.equal(el("api-elapsed").disabled, true);
  assert.equal(el("api-usage").disabled, true);
  for (const id of consentIds) assert.equal(el(id).checked, true, `${id} changed during backend switch`);
  assert.match(el("api-check-reason").textContent, /利用キー/);
  assert.equal(setupPage.sent.length, 0);
  assert.equal(requests(), 0);
  el("api-elapsed").value = "300"; el("api-elapsed").dispatch("input");
  el("api-usage").value = "420"; el("api-usage").dispatch("input");
  el("api-use-saved").checked = true; el("api-use-saved").dispatch("input");
  assert.equal(el("api-check").disabled, false);
  el("api-check").click();
  const sent = setupPage.sent.at(-1);
  assert.equal(sent.action, "prepare");
  assert.equal(sent.settings.budget_mode, "browser-user-operation");
  assert.equal(sent.settings.technical_short, false);
  assert.equal(sent.settings.managed_response_stop, false);
  assert.equal(sent.settings.private_proxy, true);
  assert.deepEqual([sent.settings.elapsed, sent.settings.usage], [0, 0]);
  assert.equal(setupPage.sent.length, 1, "only the explicit prepare may be sent");
  assert.equal(requests(), 0);
}
{
  const {el, setupPage, requests} = technicalChoiceFixture(true);
  selectBrowserLive(el); setShortChoice(el);
  // Even re-entering 120 is a user edit, not a short-mode-owned value.
  el("api-elapsed").value = "120"; el("api-elapsed").dispatch("input");
  el("api-usage").value = "137"; el("api-usage").dispatch("input");
  setupPage.receive({type:"setup",action:"status",phase:"idle",test_backend:false});
  assert.deepEqual([el("api-elapsed").value, el("api-usage").value], ["0", "0"]);
  assert.equal(el("api-technical-short").checked, false);
  assert.equal(el("api-managed-stop").checked, false);
  assert.equal(el("api-private-proxy").checked, false);
  assert.equal(el("api-check").disabled, true);
  assert.match(el("api-check-reason").textContent, /利用キー/);
  assert.equal(setupPage.sent.length, 0);
  assert.equal(requests(), 0);
}
for (const transition of ["source", "mode"]) {
  const {el, setupPage, requests} = technicalChoiceFixture(false);
  if (transition === "source") { el("api-mode").value = "live"; el("api-mode").onchange(); }
  else { el("api-source").value = "browser-pcm"; el("api-source").onchange(); }
  setShortChoice(el);
  assert.equal(el("api-technical-short").checked, true);
  if (transition === "source") { el("api-source").value = "browser-pcm"; el("api-source").onchange(); }
  else { el("api-mode").value = "live"; el("api-mode").onchange(); }
  assert.equal(el("api-technical-short").checked, false, transition);
  assert.equal(el("api-managed-stop").checked, false, transition);
  assert.deepEqual([el("api-elapsed").value, el("api-usage").value], ["0", "0"]);
  assert.equal(setupPage.sent.length, 0);
  assert.equal(requests(), 0);
}
{
  const {el, setupPage, requests} = technicalChoiceFixture(true);
  selectBrowserLive(el);
  for (const id of ["api-use-saved", "api-private-proxy", "api-spec", "api-live-consent",
    "api-backend-consent", "api-external-consent"]) el(id).checked = true;
  setShortChoice(el);
  assert.equal(el("api-check").disabled, false);
  el("api-check").click();
  const captured = setupPage.sent.at(-1);
  assert.equal(captured.action, "prepare");
  assert.equal(captured.settings.technical_short, true);
  assert.equal(captured.settings.managed_response_stop, true);
  assert.equal(captured.settings.private_proxy, true);
  assert.deepEqual([captured.settings.elapsed, captured.settings.usage], [120, 120]);
  assert.equal(Object.hasOwn(captured.settings, "budget_mode"), false);
  for (const phase of ["prepared", "running"]) {
    setupPage.receive({type:"setup",action:"status",phase,test_backend:false});
    assert.equal(el("api-technical-short").checked, true, phase);
    assert.equal(el("api-managed-stop").checked, true, phase);
    assert.equal(el("api-technical-short").disabled, true, phase);
    assert.deepEqual([el("api-elapsed").value, el("api-usage").value], ["120", "120"]);
    assert.equal(el("api-private-proxy").checked, true, phase);
    assert.equal(captured.settings.technical_short, true);
    assert.deepEqual([captured.settings.elapsed, captured.settings.usage], [120, 120]);
  }
  assert.equal(setupPage.sent.length, 1, "status changes must not prepare or start again");
  assert.equal(requests(), 0);
}
console.log("PASS: technical choice scope, timing ownership and captured preparation remain separate.");

// Existing setup/control fixture: key failures are not call failures, while
// another rejected setup operation remains visible and cannot be cleared by a key reply.
{
  const f = createFixtureDocument(), start = Socket.instances.length;
  const page = {...context, document:f.document, window:{addEventListener() {}}};
  vm.runInNewContext(script, page, {filename:"app-state-recovery-regression.js", timeout:5000});
  const setupPage = Socket.instances.slice(start).find(s => s.url.endsWith("/setup"));
  const callPage = Socket.instances.slice(start).find(s => s.url.endsWith("/control"));
  const el = id => f.elements.get(id);
  setupPage.receive({type:"ready", token:"state-fixture", phase:"idle", key_state:"not_saved", test_backend:false,
    budget:{mode:"browser-user-operation",allowed:true,reason:"user_confirmation"}});
  callPage.onopen(); callPage.receive(idleStatus);
  setupPage.receive({type:"setup",action:"save-key",ok:false,phase:"idle",key_state:"not_saved"});
  assert.match(el("customer-key-feedback").textContent, /保存できません.*再入力して保存を再試行.*入力したキーで開始/);
  assert.doesNotMatch(el("journey-state").textContent, /会話または操作を完了できません/);
  setupPage.receive({type:"setup",action:"audio-prepare",ok:false,phase:"idle",key_state:"not_saved"});
  assert.match(el("journey-state").textContent, /会話または操作を完了できません/);
  setupPage.receive({type:"setup",action:"save-key",ok:true,phase:"idle",key_state:"saved"});
  assert.match(el("journey-state").textContent, /会話または操作を完了できません/);
  setupPage.receive({type:"setup",action:"prepare",ok:true,phase:"running",browser_audio_selected:true});
  const live = {...idleStatus,entrypoint:"incoming",incoming_mode:"live",state:"mock-ai",asterisk:true,rust:true,target_attached:true,
    binding:{call_record_id:"recovery-fixture",connection_generation:5,owner:"ai"},
    external_caller:{available:false,ready:true,counts:{}}};
  vm.runInNewContext('callerBinding={call_record_id:"recovery-fixture",connection_generation:5}; callerStream={getTracks:()=>[{readyState:"ended",stop(){}}]}', page);
  callPage.receive(live);
  assert.match(el("call-state").textContent, /マイクの接続を確認できません/);
  assert.equal(f.document.body.dataset.showEmergency, "true");
  assert.equal(el("stop").disabled, false);
  el("stop").click();
  const emergency = Socket.instances.at(-1);
  emergency.onopen();
  assert.deepEqual(emergency.sent.at(-1), {action:"stop",...live.binding});
  callPage.receive({...live,state:"ending"});
  assert.equal(el("hangup").disabled, true);
  assert.equal(el("stop").disabled, false);
  assert.equal(f.document.body.dataset.showEmergency, "true");
  const endingSocketCount = Socket.instances.length;
  el("stop").click();
  assert.equal(Socket.instances.length, endingSocketCount + 1);
  const endingStop = Socket.instances.at(-1);
  endingStop.onopen();
  assert.deepEqual(endingStop.sent[0], {action:"stop",...live.binding});
  endingStop.receive({type:"result",ok:true});
  assert.match(el("action-message").textContent, /安全停止を要求.*実際の終了は別に確認/);
  assert.doesNotMatch(el("action-message").textContent, /試験停止/);
  callPage.receive({...live,state:"ending",target_attached:false});
  assert.equal(f.document.body.dataset.showEmergency, "false");
  assert.equal(el("stop").disabled, true);
  assert.match(el("journey-next").textContent, /終了の操作や確認はできません.*表示中の内容を保全.*接続先/);
  el("stop").click();
  assert.equal(Socket.instances.length, endingSocketCount + 1);
  const sent = callPage.sent.length;
  el("hangup").click();
  assert.equal(callPage.sent.length, sent);
  setupPage.receive({type:"setup",action:"status",ok:true,phase:"finished"});
  callPage.receive({...live,state:"fault",target_attached:false,asterisk:false,rust:false,history_save:"not-attempted",transcript_save:"incomplete",
    summary:{channel_observation:{ended:false},end_reason:"end-unconfirmed",fields:idleStatus.fields,
      identifiers:{call_record_id:"recovery-fixture"}}});
  assert.equal(el("end-recheck").hidden, false);
  assert.match(el("beginner-result-state").textContent, /終了は未確認/);
  assert.match(el("beginner-save").textContent, /保存は開始されていません/);
  assert.match(el("beginner-transcript-brief").textContent, /保存未完了/);
  el("beginner-results").click();
  assert.equal(el("beginner-results").hidden, true);
  setupPage.receive({type:"setup",action:"status",ok:true,phase:"idle"});
  callPage.receive(idleStatus);
  assert.equal(el("beginner-result").hidden, true);
}
console.log("PASS: key failure isolation, disconnected microphone, ending and independent terminal states.");

// PC-call confirmation is reached from settings without preparing a call,
// sending a request, or acquiring a microphone before explicit consent.
{
  const f = createFixtureDocument(), start = Socket.instances.length;
  const page = {...context,document:f.document,window:{addEventListener() {}}};
  vm.runInNewContext(script,page,{filename:"app-settings-pc-entry-regression.js",timeout:5000});
  const sockets = Socket.instances.slice(start), setupPage = sockets.find(s => s.url.endsWith("/setup"));
  const callPage = sockets.find(s => s.url.endsWith("/control")), el = id => f.elements.get(id);
  setupPage.receive({type:"ready",token:"settings-fixture",phase:"idle",key_state:"saved",
    budget:{mode:"browser-user-operation",allowed:true}});
  callPage.onopen(); callPage.receive(idleStatus);
  el("nav-settings").click();
  assert.equal(f.document.body.dataset.view, "settings");
  assert.equal(el("customer-key-edit").open, false);
  assert.equal(el("settings-pc-start").disabled, false);
  const before = setupPage.sent.length, microphones = microphoneRequests;
  el("settings-pc-start").click();
  assert.equal(f.document.body.dataset.view, "reception");
  assert.equal(el("beginner-confirm").hidden, false);
  assert.equal(el("beginner-terms").checked, false);
  assert.equal(el("beginner-cost").checked, false);
  assert.equal(el("beginner-confirm-start").disabled, true);
  assert.equal(setupPage.sent.length, before);
  assert.equal(microphoneRequests, microphones);
  assert.match(css, /body\[data-view="reception"\]:not\(\[data-rearmed="true"\]\) #beginner-start \{ display:none; \}/);
}

// A finished setup's public diagnostic distinguishes a definite connection
// failure from an unconfirmed connection. Other UI errors keep their own facts.
{
  const f = createFixtureDocument(), start = Socket.instances.length;
  const page = {...context,document:f.document,window:{addEventListener() {}}};
  vm.runInNewContext(script,page,{filename:"app-startup-outcome-regression.js",timeout:5000});
  const sockets = Socket.instances.slice(start), setupPage = sockets.find(s => s.url.endsWith("/setup"));
  const callPage = sockets.find(s => s.url.endsWith("/control")), el = id => f.elements.get(id);
  setupPage.receive({type:"ready",token:"startup-fixture",phase:"idle",key_state:"saved",
    budget:{mode:"browser-user-operation",allowed:true}});
  callPage.onopen(); callPage.receive(idleStatus);
  vm.runInNewContext('beginnerError="接続を完了できませんでした。もう一度確認してください。";renderJourney()',page);
  assert.equal(el("journey-state").textContent, "接続を完了できませんでした");
  assert.match(el("journey-next").textContent, /設定と接続先.*終了を確認できません/);
  assert.equal(f.document.body.dataset.journeyTone, "error");
  vm.runInNewContext('beginnerError="開始条件を確認できません。キーと設定を確認してください。";renderJourney()',page);
  assert.equal(el("journey-state").textContent, "開始条件を確認できません");
  assert.doesNotMatch(el("journey-state").textContent, /AI|接続.*失敗/);
  assert.equal(f.document.body.dataset.journeyTone, "warning");
  vm.runInNewContext('beginnerError="中止を確認できませんでした。接続と試験状態を確認してください。";renderJourney()',page);
  assert.equal(el("journey-state").textContent, "中止を確認できませんでした");
  assert.equal(f.document.body.dataset.journeyTone, "warning");
  vm.runInNewContext('beginnerError=""',page);
  const outcome = (failure,stage="connect_attempt",reason="error") => setupPage.receive({
    type:"setup",action:"status",ok:true,phase:"finished",result:{reason,finalization:"unconfirmed",
      startup_diagnostic:{stage,failure}}});
  outcome("connection_refused");
  assert.equal(el("journey-state").textContent, "AIへの接続を完了できませんでした");
  assert.equal(f.document.body.dataset.journeyTone, "error");
  assert.equal(el("beginner-reset").disabled, true);
  outcome("timeout");
  assert.equal(el("journey-state").textContent, "AIとの接続状態は未確認です");
  assert.equal(f.document.body.dataset.journeyTone, "warning");
  outcome("timeout","ws_established");
  assert.equal(el("journey-state").textContent, "AIの準備が完了したか確認できません");
  outcome("unknown");
  assert.match(el("journey-state").textContent, /会話の状態は未確認/);
  outcome("connection_refused","connect_attempt","price-or-settings-unavailable");
  assert.match(el("journey-state").textContent, /会話の状態は未確認/);
  setupPage.receive({type:"setup",action:"status",ok:true,phase:"idle"});
  setupPage.receive({type:"setup",action:"status",ok:true,phase:"finished",result:null});
  assert.match(el("journey-state").textContent, /会話の状態は未確認/);
  // Startup failures retain an IncomingConsole even before a call and its
  // terminal summary exist. This is the public shape used by the existing
  // connector-rejection and timeout tests, not the fallback mock console.
  const startupFault = {...idleStatus,entrypoint:"incoming",incoming_mode:"live",state:"fault",
    binding:{call_record_id:"startup-fault-fixture",connection_generation:1,owner:"ai"},
    target_attached:false,history_save:"not-attempted",transcript_save:"not-attempted"};
  callPage.receive(startupFault);
  outcome("connection_refused","connect_attempt","incoming-fault");
  assert.equal(el("journey-state").textContent, "AIへの接続を完了できませんでした");
  assert.equal(f.document.body.dataset.journeyTone, "error");
  assert.match(el("journey-next").textContent, /受付結果を見る.*接続先/);
  outcome("timeout","connect_attempt","incoming-timeout");
  assert.equal(el("journey-state").textContent, "AIとの接続状態は未確認です");
  assert.equal(f.document.body.dataset.journeyTone, "warning");
  assert.equal(el("beginner-reset").disabled, true);
  assert.equal(el("beginner-result-collapse").hidden, true);
  assert.equal(el("beginner-start").hidden, true);
  outcome("timeout","session_start_sent","incoming-fault");
  assert.equal(el("journey-state").textContent, "AIの準備が完了したか確認できません");
  // Diagnostic display must not override an admitted call's end observation,
  // nor remove the target-bound stop route while a target remains attached.
  callPage.receive({...startupFault,target_attached:true});
  assert.equal(el("stop").disabled, false);
  assert.equal(f.document.body.dataset.showEmergency, "true");
  assert.match(el("journey-next").textContent, /安全停止を要求.*終了は別に確認/);
  callPage.receive({...startupFault,summary:{channel_observation:{ended:false},
    end_reason:"end-unconfirmed",fields:idleStatus.fields}});
  assert.equal(el("journey-state").textContent, "会話が終わったか確認できません");
  assert.equal(el("end-recheck").hidden, false);
  assert.equal(el("beginner-reset").disabled, true);
  assert.equal(setupPage.sent.length, 0);
  assert.match(css, /data-journey-tone="warning"[\s\S]*?background:#fff5df/);
  assert.match(css, /data-journey-tone="error"[\s\S]*?background:#fff0ed/);
  assert.match(css, /data-journey-tone="success"[\s\S]*?background:#e9f4ee/);
  assert.match(css, /body\[data-view="reception"\]\[data-rearmed="true"\] \.workspace-content > \.columns \{ display:none; \}/);
  assert.match(css, /body\[data-view="reception"\]\[data-rearmed="true"\] #beginner-intro,[\s\S]*?#beginner-start-explanation \{ display:none; \}/);
}
console.log("PASS: fictional startup failure, uncertainty and unrelated operation errors remain distinct.");

const recoveryCheck = (async () => {
  const f = createFixtureDocument(), start = Socket.instances.length;
  const binding = {call_record_id:"recheck-fixture",connection_generation:9,owner:"ai"};
  const terminal = {...idleStatus,entrypoint:"incoming",incoming_mode:"live",state:"fault",binding,
    history_save:"not-attempted",transcript_save:"incomplete",
    summary:{channel_observation:{ended:false},end_reason:"end-unconfirmed",fields:idleStatus.fields,
      identifiers:{call_record_id:binding.call_record_id}}};
  let response = {...terminal,binding:{...binding,call_record_id:"other-fixture"}};
  const page = {...context,document:f.document,window:{addEventListener() {}},fetch:async url => ({
    ok:true,json:async () => url === "/status" ? response : {records:[],last_write_status:"none"}})};
  vm.runInNewContext(script,page,{filename:"app-end-recheck-regression.js",timeout:5000});
  const sockets = Socket.instances.slice(start);
  const setupPage = sockets.find(s => s.url.endsWith("/setup")), callPage = sockets.find(s => s.url.endsWith("/control"));
  const el = id => f.elements.get(id);
  setupPage.receive({type:"ready",token:"fixture-owner",phase:"running",run_nonce:"owned-nonce",browser_audio_selected:true,
    budget:{mode:"browser-user-operation",allowed:true}});
  callPage.onopen(); callPage.receive(terminal);
  const setupBefore = setupPage.sent.length, controlBefore = callPage.sent.length;
  await el("end-recheck").onclick();
  assert.match(el("end-recheck-feedback").textContent, /再確認できません.*終了したとは限りません/);
  assert.equal(vm.runInNewContext("lastStatus.binding.call_record_id",page), binding.call_record_id);
  response = {...terminal,binding:{...binding,owner:"human"}};
  await el("end-recheck").onclick();
  assert.match(el("end-recheck-feedback").textContent, /再確認できません/);
  response = terminal;
  await el("end-recheck").onclick();
  assert.match(el("end-recheck-feedback").textContent, /未確認のまま.*終話を証明できません/);
  assert.equal(el("journey-next").textContent, "終了は未確認です。");
  assert.match(el("beginner-save").textContent, /保存は開始されていません/);
  assert.match(el("beginner-transcript-brief").textContent, /保存未完了/);
  assert.equal(setupPage.sent.length, setupBefore);
  assert.equal(callPage.sent.length, controlBefore);
  // A retained terminal projection is not an active call, even if setup status lags.
  assert.equal(el("beginner-stop").hidden, true);
  assert.equal(el("stop").disabled, true);
  el("beginner-stop").click(); el("stop").click();
  assert.equal(setupPage.sent.length, setupBefore);
  assert.equal(callPage.sent.length, controlBefore);
  assert.match(el("end-recheck-feedback").textContent, /切り離し後の通話先は再確認できない/);
  console.log("PASS: terminal recheck remains read-only and cannot stop a detached target.");
})();

// The isolated personal URL claims only its own setup socket. All media and
// network objects below are fakes; selecting and preparing never acquires a mic.
(async () => {
  const fixture = createFixtureDocument(), firstSocket = Socket.instances.length;
  const capability = "P".repeat(43);
  let fakeMicRequests = 0, scrubbed = null;
  const track = {readyState:"live", stop() {}, addEventListener() {}};
  const stream = {getTracks:() => [track], getAudioTracks:() => [track]};
  class FakeAudioContext {
    constructor() { this.state = "running"; this.audioWorklet = {addModule:async () => {}}; this.destination = {}; }
    async resume() {}
    async close() { this.state = "closed"; }
    createMediaStreamSource() { return {connect() {}, disconnect() {}}; }
  }
  class FakeWorklet {
    constructor() { this.port = {postMessage() {}}; }
    connect() {}
    disconnect() {}
  }
  const page = {...context, document:fixture.document,
    location:{host:"127.0.0.1:9876", hash:"#personal-browser=" + capability, pathname:"/", search:""},
    window:{addEventListener() {}, history:{replaceState(_state, _title, url) { scrubbed = url; }}},
    navigator:{mediaDevices:{async getUserMedia() { fakeMicRequests++; return stream; }}},
    AudioContext:FakeAudioContext, AudioWorkletNode:FakeWorklet};
  vm.runInNewContext(script, page, {filename:"app-personal-browser-fixture.js", timeout:5000});
  vm.runInNewContext("Date.now = () => Date.parse('2026-11-16T14:00:00Z')", page);
  assert.equal(scrubbed, "/");
  const sockets = Socket.instances.slice(firstSocket);
  const setupPage = sockets.find(socket => socket.url.endsWith("/setup"));
  const controlPage = sockets.find(socket => socket.url.endsWith("/control"));
  const el = id => fixture.elements.get(id);
  setupPage.receive({type:"ready", token:"owned-fixture", phase:"idle", key_state:"saved", test_backend:false,
    budget:{mode:"external-self-confirmation", allowed:false, reason:"already_used"}});
  assert.equal(setupPage.sent.length, 1);
  assert.equal(setupPage.sent[0].action, "claim-personal-browser");
  assert.equal(setupPage.sent[0].capability, capability);
  assert.equal(fakeMicRequests, 0);
  setupPage.receive({type:"setup",action:"claim-personal-browser",ok:true,phase:"idle",key_state:"saved",
    budget:{mode:"external-self-confirmation",allowed:true,reason:"external_confirmation"}});
  controlPage.onopen(); controlPage.receive(idleStatus);
  el("beginner-start").click();
  for (const id of ["beginner-terms", "beginner-cost"]) { el(id).checked = true; el(id).dispatch("input"); }
  assert.equal(el("beginner-confirm-start").disabled, false);
  el("beginner-confirm-start").click();
  const captured = setupPage.sent.at(-1);
  assert.equal(captured.action, "prepare");
  assert.equal(captured.settings.browser_audio, true);
  assert.equal(captured.settings.private_proxy, false);
  assert.deepEqual([captured.settings.model, captured.settings.voice, captured.settings.backend_model,
                    captured.settings.elapsed, captured.settings.usage], ["gpt-live-1","harema","gpt-6-luna",300,420]);
  assert.equal(fakeMicRequests, 0);
  setupPage.receive({type:"setup",action:"prepare",ok:true,phase:"prepared",browser_audio_selected:true,
    preparation_nonce:"owned-nonce",budget:{mode:"external-self-confirmation",allowed:true,reason:"external_confirmation"}});
  assert.equal(setupPage.sent.at(-1).action, "start");
  assert.equal(setupPage.sent.at(-1).nonce, "owned-nonce");
  assert.equal(fakeMicRequests, 0);
  setupPage.receive({type:"setup",action:"start",ok:true,phase:"running",browser_audio_selected:true});
  controlPage.receive({...idleStatus, state:"greeting", entrypoint:"incoming",
    binding:{call_record_id:"fake-call",connection_generation:1},
    external_caller:{available:true,ready:false}});
  await vm.runInNewContext("prepareCaller()", page);
  const media = Socket.instances.slice(firstSocket).find(socket => socket.url.endsWith("/external-caller"));
  assert(media, "explicit fake microphone action opens the caller socket");
  assert.equal(fakeMicRequests, 1);
  media.onopen();
  assert.equal(media.sent[0].personal_browser_capability, capability);
  assert.equal(media.sent[0].clock, "browser-v1");
  assert.equal(media.sent[0].call_record_id, "fake-call");
  console.log("PASS: personal browser claim, owned nonce and fake-microphone binding.");
})().catch(error => { console.error(error); process.exitCode = 1; });


// The detailed, separately opted-in route must describe an enabled start as
// ready, while an actual refusal remains a refusal. No start or mic is used.
{
  const fixture = createFixtureDocument(), firstSocket = Socket.instances.length;
  let microphoneRequests = 0;
  const page = {...context, document:fixture.document, window:{addEventListener() {}},
    navigator:{mediaDevices:{getUserMedia() { microphoneRequests++; throw new Error("unexpected microphone"); }}}};
  vm.runInNewContext(script, page, {filename:"app-detailed-prepared-fixture.js", timeout:5000});
  // This fixture exercises the approved pre-expiry branch, independent of the host clock.
  vm.runInNewContext("Date.now = () => Date.parse('2026-11-16T14:00:00Z')", page);
  const sockets = Socket.instances.slice(firstSocket);
  const setupPage = sockets.find(socket => socket.url.endsWith("/setup"));
  const controlPage = sockets.find(socket => socket.url.endsWith("/control"));
  const el = id => fixture.elements.get(id);
  setupPage.receive({type:"ready",token:"prepared-fixture",phase:"idle",key_state:"saved",test_backend:false});
  controlPage.onopen(); controlPage.receive(idleStatus);
  el("api-mode").value = "live"; el("api-mode").onchange();
  el("api-source").value = "browser-pcm"; el("api-source").onchange();
  for (const id of ["api-use-saved", "api-spec", "api-live-consent", "api-backend-consent",
                    "api-external-consent", "api-external-cost-confirmed", "api-private-proxy"]) el(id).checked = true;
  el("api-external-cost-confirmed").dispatch("input");
  el("api-check").click();
  assert.equal(setupPage.sent.at(-1).settings.private_proxy, true);
  setupPage.receive({type:"setup",action:"prepare",ok:false,phase:"idle",
    budget:{mode:"external-self-confirmation",allowed:true,reason:"external_confirmation"}});
  assert.equal(el("api-start").disabled, true);
  assert.match(el("api-start-reason").textContent, /操作.*拒否.*設定.*確認/);
  assert.equal(setupPage.sent.filter(message => message.action === "start").length, 0);
  assert.equal(microphoneRequests, 0);
  el("api-check").click();
  setupPage.receive({type:"setup",action:"prepare",ok:true,phase:"prepared",browser_audio_selected:true,
    private_proxy_selected:true,preparation_nonce:"prepared-nonce",
    budget:{mode:"external-self-confirmation",allowed:true,reason:"external_confirmation"}});
  assert.equal(el("api-start").disabled, false);
  assert.equal(el("journey-state").textContent, "開始の準備ができました");
  assert.match(el("journey-next").textContent, /今回1回だけ実API試験を開始/);
  assert.match(el("journey-next").textContent, /マイクの取得はその後の別操作/);
  // A captured, unsaved one-time key is valid for this preparation too.
  setupPage.receive({type:"setup",action:"status",ok:true,phase:"prepared",key_state:"not_saved",
    browser_audio_selected:true,preparation_nonce:"prepared-nonce",
    budget:{mode:"external-self-confirmation",allowed:true,reason:"external_confirmation"}});
  assert.match(el("beginner-key").textContent, /今回のキーは形式を確認/);
  assert.equal(el("beginner-key-settings").hidden, true);
  setupPage.receive({type:"setup",action:"status",ok:true,phase:"prepared",browser_audio_selected:true,
    preparation_nonce:"prepared-nonce",budget:{mode:"external-self-confirmation",allowed:false,reason:"pending"}});
  assert.equal(el("api-start").disabled, true);
  assert.equal(el("journey-state").textContent, "開始できません");
  assert.equal(setupPage.sent.filter(message => message.action === "start").length, 0);
  assert.equal(microphoneRequests, 0);
}

// Exercise the actual entrypoint and prepared reply on each side of both
// previously stated deadlines, including a clock change while preparing.
for (const boundary of ["2026-11-15T03:50:33Z", "2026-11-15T12:00:00Z"]) {
  for (const delta of [-1000, 0, 1000]) {
    const fixture = createFixtureDocument(), firstSocket = Socket.instances.length;
    let microphoneRequests = 0;
    const page = {...context, document: fixture.document, window:{addEventListener() {}},
      navigator:{mediaDevices:{getUserMedia() { microphoneRequests++; throw new Error("unexpected microphone"); }}}};
    vm.runInNewContext(script, page, {filename:"app-time-fixture.js", timeout:5000});
    vm.runInNewContext(`Date.now = () => ${Date.parse(boundary) + delta}`, page);
    const sockets = Socket.instances.slice(firstSocket);
    const setupTime = sockets.find(socket => socket.url.endsWith("/setup"));
    const controlTime = sockets.find(socket => socket.url.endsWith("/control"));
    const el = id => fixture.elements.get(id);
    setupTime.receive({type:"ready",token:"time-fixture",phase:"idle",key_state:"saved",test_backend:false,
      budget:{mode:"external-self-confirmation",allowed:true,reason:"external_confirmation"}});
    controlTime.onopen(); controlTime.receive(idleStatus);
    assert.equal(setupTime.sent.length, 0, "opening the page must not prepare or start");
    assert.doesNotMatch(el("journey-next").textContent, /価格根拠|期限切れ/);
    el("beginner-start").click();
    assert.equal(el("beginner-terms").checked, false);
    assert.equal(el("beginner-cost").checked, false);
    el("beginner-terms").checked = true; el("beginner-terms").dispatch("input");
    el("beginner-confirm-start").click();
    assert.equal(setupTime.sent.length, 0, "cost confirmation must remain explicit");
    el("beginner-cost").checked = true; el("beginner-cost").dispatch("input");
    el("beginner-confirm-start").click();
    assert.equal(setupTime.sent.at(-1).action, "prepare");
    assert.equal(setupTime.sent.at(-1).settings.external_cost_confirmed, true);
    assert.equal(setupTime.sent.at(-1).settings.private_proxy, false);
    assert.equal(setupTime.sent.filter(message => message.action === "start").length, 0);
    vm.runInNewContext(`Date.now = () => ${Date.parse(boundary) + 1000}`, page);
    setupTime.receive({type:"setup",action:"prepare",ok:true,phase:"prepared",preparation_nonce:"time-nonce",
      budget:{mode:"external-self-confirmation",allowed:true,reason:"external_confirmation"}});
    assert.equal(setupTime.sent.at(-1).action, "start");
    assert.equal(setupTime.sent.at(-1).nonce, "time-nonce");
    assert.equal(setupTime.sent.filter(message => message.action === "start").length, 1);
    assert.equal(microphoneRequests, 0);
  }
}
control.receive(idleStatus);
// The running server can safely refuse after its source changes. Show that
// actual refusal, and never turn a checked confirmation into a prepare.
{
  const fixture = createFixtureDocument(), firstSocket = Socket.instances.length;
  const page = {...context, document:fixture.document, window:{addEventListener() {}}};
  vm.runInNewContext(script, page, {filename:"app-runtime-refusal.js", timeout:5000});
  // Keep this refusal distinct from the independent expiry boundary checks.
  vm.runInNewContext("Date.now = () => Date.parse('2026-11-16T14:00:00Z')", page);
  const sockets = Socket.instances.slice(firstSocket);
  const setupPage = sockets.find(socket => socket.url.endsWith("/setup"));
  const controlPage = sockets.find(socket => socket.url.endsWith("/control"));
  const el = id => fixture.elements.get(id);
  setupPage.receive({type:"ready",token:"runtime-fixture",phase:"idle",key_state:"saved",test_backend:false,
    budget:{mode:"external-self-confirmation",allowed:false,reason:"runtime_changed"}});
  controlPage.onopen(); controlPage.receive(idleStatus);
  assert.match(el("journey-state").textContent, /開始できません/);
  assert.match(el("journey-next").textContent, /実行環境の変更が検出/);
  assert.equal(el("start").disabled, false);
  el("beginner-start").click();
  el("beginner-terms").checked = true; el("beginner-terms").dispatch("input");
  el("beginner-cost").checked = true; el("beginner-cost").dispatch("input");
  assert.equal(el("beginner-confirm-start").disabled, true);
  assert.match(el("beginner-confirm-reason").textContent, /実行環境の変更が検出/);
  el("beginner-confirm-start").click();
  assert.equal(setupPage.sent.filter(message => message.action !== "status").length, 0);
}
// Match the public ready projection, including the absence of another
// socket's nonce. A used-slot refusal and preparation ownership are separate.
const usedBudget = {mode:"external-self-confirmation",allowed:false,reason:"already_used"};
const actionsBeforeUsed = setup.sent.length;
setup.receive({type:"ready",token:"fixture",phase:"prepared",key_state:"saved",test_backend:false,budget:usedBudget});
assert.match($("journey-state").textContent, /別の画面で準備中/);
assert.match($("journey-next").textContent, /単回枠は使用済み/);
assert.match($("journey-next").textContent, /キーを再入力しても解除されません/);
assert.match($("journey-next").textContent, /この画面からは開始や取消ができません/);
assert.match($("journey-next").textContent, /受付履歴.*設定.*切り替えは準備の中止ではありません/);
assert.match($("journey-next").textContent, /準備が解除され.*ボタンが有効なら.*非課金の模擬体験/);
assert.match($("activity-detail").textContent, /会話はまだ始まっていません/);
assert.doesNotMatch($("activity-detail").textContent, /試験は続きます/);
assert.equal($("beginner-stop").hidden, true);
assert.equal($("api-cancel").disabled, true);
assert.equal($("api-start").disabled, true);
assert.equal($("start").disabled, true);
$("api-cancel").click();
assert.equal(setup.sent.length, actionsBeforeUsed);
// A separate mock can still be active when another socket owns preparation.
// Its stop must target the mock control channel, never the foreign setup.
control.receive({...idleStatus,state:"mock-ai"});
assert.match($("journey-state").textContent, /別の模擬体験で応対中/);
assert.doesNotMatch($("activity-detail").textContent, /試験は続きます/);
assert.equal($("beginner-stop").textContent, "模擬体験を停止する");
assert.equal($("beginner-stop").hidden, false);
const beforeMockStop = setup.sent.length;
$("beginner-stop").click();
assert.equal(setup.sent.length, beforeMockStop, "foreign preparation received a cancel");
const mockStop = Socket.instances.at(-1);
assert(mockStop.url.endsWith("/control"));
mockStop.onopen();
assert.deepEqual(mockStop.sent.at(-1), {action:"stop"});
// An active mock is not the retained result of a previous trial. Another
// socket's preparation must not hide its actual failed/human state.
for (const [status, statePattern, warningPattern] of [
  [{state:"handoff-failed",handoff:"受付凍結未確認・AI停止を維持"}, /交代未成立・AI停止中/, /AIへは自動復帰しません/],
  [{state:"mock-ai",handoff:"準備未確認・交代は実行していません"}, /交代準備.*未確認/, /交代は実行しておらず、AIは停止していません/],
  [{state:"mock-ai",handoff:"準備失敗・元応対を維持"}, /交代の準備に失敗/, /元のAI応対を維持/],
  [{state:"human",human:{...idleStatus.human,ready:false}}, /音声が切断/, /AIへは自動復帰しません/],
]) {
  control.receive({...idleStatus,...status});
  assert.match($("journey-state").textContent, statePattern);
  assert.match($("journey-next").textContent, warningPattern);
  assert.match($("journey-next").textContent, /模擬体験を停止する/);
  assert.equal(document.body.dataset.callView, "true", "active mock details were hidden by preparation");
  assert.equal($("activity-state").textContent, $("journey-state").textContent);
  assert.equal($("activity-detail").textContent, $("journey-next").textContent);
  assert.equal($("handoff").disabled, true);
  assert.equal($("hangup").disabled, true);
  assert.equal($("example").disabled, true);
  assert.equal($("stop").disabled, false);
  assert.equal($("api-cancel").disabled, true);
  const beforeFailureStop = setup.sent.length;
  $("beginner-stop").click();
  const failedMockStop = Socket.instances.at(-1);
  assert(failedMockStop.url.endsWith("/control"));
  failedMockStop.onopen();
  assert.deepEqual(failedMockStop.sent.at(-1), {action:"stop"});
  assert.equal(setup.sent.length, beforeFailureStop, "failed mock stop cancelled a foreign preparation");
}
control.receive(idleStatus);
// Even without a nonce, the actual refusal must not be hidden by the nonce
// message. Only the socket that prepared may cancel its own preparation.
setup.receive({type:"setup",action:"prepare",ok:true,phase:"prepared",test_backend:false,budget:usedBudget});
assert.match($("journey-state").textContent, /開始できません/);
assert.match($("journey-next").textContent, /単回枠は使用済み.*キーを再入力しても解除されません/);
assert.match($("journey-next").textContent, /接続を中止する.*中止しても使用済みの単回枠は戻りません/);
assert.equal($("beginner-stop").hidden, false);
assert.equal($("api-cancel").disabled, false);
assert.equal($("api-start").disabled, true);
setup.receive({type:"setup",action:"status",ok:true,phase:"prepared",preparation_nonce:"fixture-owned",budget:usedBudget});
assert.equal($("api-start").disabled, true, "a nonce must not override the used-slot refusal");
assert.match($("api-start-reason").textContent, /単回枠は使用済み/);
setup.receive({type:"setup",action:"status",ok:true,phase:"prepared",test_backend:true,budget:usedBudget});
assert.equal($("api-start").disabled, true);
assert.equal($("api-start-test").disabled, false);
assert.match($("api-start-reason").textContent, /テスト用設定/);
assert.doesNotMatch($("api-start-reason").textContent, /単回枠は使用済み/);
setup.receive({type:"setup",action:"status",ok:true,phase:"prepared",test_backend:false,
  budget:{mode:"external-self-confirmation",allowed:false,reason:"settings_mismatch"}});
assert.match($("api-start-reason").textContent, /設定が一致していません.*Dots/);
assert.doesNotMatch($("api-start-reason").textContent, /3\. 試す|単回枠は使用済み/);
setup.receive({type:"setup",action:"status",ok:true,phase:"prepared",
  budget:{mode:"external-self-confirmation",allowed:false,reason:"pending"}});
assert.match($("api-start-reason").textContent, /終了が未確認/);
assert.doesNotMatch($("api-start-reason").textContent, /使用済み/);
setup.receive({type:"setup",action:"status",ok:true,phase:"prepared",
  budget:{mode:"external-self-confirmation",allowed:false,reason:"unavailable"}});
assert.match($("api-start-reason").textContent, /開始条件を確認できない/);
assert.doesNotMatch($("api-start-reason").textContent, /3\. 試す|使用済み/);
setup.receive({type:"setup",action:"status",ok:true,phase:"prepared",
  budget:{mode:"another-mode",allowed:false,reason:"already_used"}});
assert.doesNotMatch($("api-start-reason").textContent, /ブラウザ相手役.*単回枠/);
setup.receive({type:"setup",action:"status",ok:true,phase:"prepared",
  budget:{mode:"external-self-confirmation",allowed:true,reason:"external_confirmation"}});
assert.equal($("api-start").disabled, true);
assert.match($("api-start-reason").textContent, /この画面の準備を確認できない/);
setup.receive({type:"setup",action:"status",ok:true,phase:"prepared",preparation_nonce:"fixture-owned",
  budget:{mode:"external-self-confirmation",allowed:true,reason:"external_confirmation"}});
assert.equal($("api-start").disabled, false);
assert.match($("journey-state").textContent, /開始の準備ができました/);
assert.doesNotMatch($("activity-detail").textContent, /試験は続きます/);
setup.receive({type:"setup",action:"cancel",ok:true,phase:"idle",key_state:"saved",test_backend:false,budget:usedBudget});
assert.equal($("start").disabled, false);
assert.match($("journey-next").textContent, /単回枠は使用済み/);
$("beginner-start").click();
$("beginner-terms").checked = true; $("beginner-terms").dispatch("input");
$("beginner-cost").checked = true; $("beginner-cost").dispatch("input");
assert.equal($("beginner-confirm-start").disabled, true);
assert.match($("beginner-confirm-reason").textContent, /単回枠は使用済み/);
$("beginner-confirm-start").click();
$("beginner-back").click();
assert.equal(setup.sent.length, actionsBeforeUsed);
control.receive({...idleStatus,state:"ended"});
assert.match($("journey-next").textContent, /受付結果を見る.*単回枠は使用済み/);
control.receive({...idleStatus,state:"fault",summary:{end_reason:"end-unconfirmed",sip_bye_confirmed:false,
  channel_observation:null,old_ai_gated:true,ai_finalization:"closed",fields:idleStatus.fields,
  identifiers:{call_record_id:"fixture-end-unconfirmed"}}});
assert.match($("journey-state").textContent, /会話が終わったか確認できません/);
assert.match($("call-state").textContent, /終話未確認/);
control.receive(idleStatus);
setup.receive({type:"setup",action:"status",ok:true,phase:"idle",
  budget:{allowed:false,reason:"unreconciled"}});
control.receive({...idleStatus, state:"mock-ai", handoff:"準備未確認・交代は実行していません"});
assert.match($("journey-state").textContent, /交代準備.*未確認/);
assert.match($("journey-next").textContent, /交代は実行しておらず.*AIは停止していません/);
assert.match($("activity-detail").textContent, /人相当へ模擬交代.*再度選ぶか「終話」/);
assert.equal($("handoff").disabled, false);
control.receive({...idleStatus, state:"mock-ai", handoff:"準備失敗・元応対を維持"});
assert.match($("journey-next").textContent, /元のAI応対を維持/);
control.receive({...idleStatus, state:"handoff-failed", handoff:"受付凍結未確認・AI停止を維持"});
assert.match($("journey-state").textContent, /交代未成立・AI停止中/);
assert.match($("journey-next").textContent, /自動復帰しません.*終話.*試験停止/);
assert.equal($("activity-detail").textContent, $("journey-next").textContent);
assert.equal($("hangup").disabled, false);
assert.equal($("stop").disabled, false);
control.receive(idleStatus);
vm.runInNewContext("setupBudget = {...setupBudget, mode:'external-self-confirmation'}; renderJourney()", context);
assert.match($("beginner-expiry").textContent, /2026年11月16日23時59分59秒.*日本時間/);
vm.runInNewContext("Date.now = () => NaN; renderJourney()", context);
assert.match($("beginner-expiry").textContent, /確認できない.*2026年11月16日23時59分59秒.*日本時間/);
vm.runInNewContext("Date.now = () => Date.parse('2026-11-16T14:59:59Z'); renderJourney()", context);
assert.match($("beginner-expiry").textContent, /2026年11月16日23時59分59秒.*日本時間.*切れ/);
vm.runInNewContext("Date.now = () => Date.parse('2026-11-16T14:00:00Z'); setupBudget = {mode:'external-self-confirmation',allowed:true,reason:'external_confirmation'}; renderJourney()", context);
$("api-private-proxy").checked = true;
const beforeBeginner = setup.sent.length;
$("beginner-start").click();
assert.equal(setup.sent.length, beforeBeginner);
assert.equal($("start").hidden, true);
assert.equal($("start").disabled, true);
assert.equal($("try-reason").hidden, true);
assert.equal($("beginner-terms").checked, false);
assert.equal($("beginner-cost").checked, false);
assert.equal($("beginner-confirm-start").disabled, true);
$("beginner-terms").checked = true; $("beginner-terms").dispatch("input");
$("beginner-confirm-start").click();
assert.equal(setup.sent.length, beforeBeginner);
$("beginner-terms").checked = false; $("beginner-terms").dispatch("input");
$("beginner-cost").checked = true; $("beginner-cost").dispatch("input");
$("beginner-confirm-start").click();
assert.equal(setup.sent.length, beforeBeginner);
$("beginner-terms").checked = true; $("beginner-terms").dispatch("input");
$("beginner-cost").checked = true; $("beginner-cost").dispatch("input");
$("beginner-confirm-start").click();
const beginnerPrepare = setup.sent.at(-1);
assert.equal(beginnerPrepare.action, "prepare");
assert.equal(beginnerPrepare.settings.private_proxy, false);
assert.equal(beginnerPrepare.settings.use_saved_key, true);
assert.equal(beginnerPrepare.settings.technical_short, false);
assert.equal(beginnerPrepare.settings.external_cost_confirmed, true);
assert.equal(setup.sent.filter(message => message.action === "start").length, 1);
// Editing a later selector cannot mutate the request already sent.
$("api-private-proxy").checked = true;
assert.equal(beginnerPrepare.settings.private_proxy, false);
setup.receive({type:"setup", action:"prepare", ok:true, phase:"prepared", private_proxy_selected:false,
  preparation_nonce:"beginner-nonce", budget:{mode:"external-self-confirmation",allowed:true,reason:"external_confirmation"}});
assert.equal(setup.sent.at(-1).action, "start");
assert.equal(setup.sent.at(-1).nonce, "beginner-nonce");
const beginnerStart = setup.sent.at(-1);

// Project the current call's capability, not the previously edited selector.
// This is the captured beginner browser-caller route, with a fake live track.
const unavailableCall = {...idleStatus, entrypoint:"incoming", incoming_mode:"live", connector_kind:"injected-test",
  state:"mock-ai", asterisk:true, rust:true, target_attached:true, binding:{call_record_id:"fixture-call",connection_generation:7,owner:"ai"},
  external_caller:{available:false,ready:true,counts:{}},
  private_proxy:{selected:false,available:false,revision:null,state:"unavailable",uncertain:false}, reception_mode:"responses"};
vm.runInNewContext(`callerBinding={call_record_id:"fixture-call",connection_generation:7};
  callerStream={getTracks:()=>[{readyState:"live",stop(){}}]}`, context);
$("api-private-proxy").checked = true; // A later selection does not enable this call.
control.receive(unavailableCall);
assert.equal($("private-proxy").hidden, true, "unselected private controls must stay hidden");
assert.equal($("private-proxy-input").disabled, true);
assert.match($("journey-next").textContent, /相手役が用件を話せます/);
assert.doesNotMatch($("journey-next").textContent, /AIに指示できます/);
control.receive({...unavailableCall,connector_kind:"authorized-live-request"});
assert.doesNotMatch($("journey-next").textContent + $("handoff-reason").textContent, /相手役/);
assert.match($("handoff-reason").textContent, /発信者と同じマイク/);
control.receive(unavailableCall);
vm.runInNewContext("browserCallerSelected=false; render(lastStatus)", context);
assert.doesNotMatch($("journey-next").textContent, /相手役/);
assert.match($("journey-next").textContent, /AIが応対中|会話の状態/);
vm.runInNewContext("browserCallerSelected=true; render(lastStatus)", context);

// Only the call-bound control channel gets the fixture text. Stage, cancel and
// replacement use the current Rust-projected revision, not a stale selection.
const callStatus = {...unavailableCall, binding:{...unavailableCall.binding,call_record_id:"fixture-private-call"},
  private_proxy:{selected:true,available:true,revision:0,state:"idle",uncertain:false}};
vm.runInNewContext('callerBinding.call_record_id="fixture-private-call"', context);
$("api-private-proxy").checked = false; // An enabled call remains enabled after a later form edit.
control.receive(callStatus);
assert.equal($("private-proxy").hidden, false);
assert.equal($("private-proxy-input").disabled, false);
assert.match($("journey-next").textContent, /必要に応じてAIに指示できます/);
for (const [state, expected] of [
  ["pending", /未送信.*保留/], ["sent", /送信を要求.*未確認/],
  ["requested", /発話を要求.*聴取・了承は未確認/],
  ["holding", /保留中.*送出済み音声は取り消せません/],
  ["cancelled", /取消.*保留中.*送信済み処理の取消は未確認/],
  ["waiting", /発話はまだ要求していません/],
  ["reviewing", /発話を要求.*送出.*未確認/],
  ["media-sent", /一部を送出.*保留中.*聴取・了承は未確認/],
]) {
  control.receive({...callStatus,private_proxy:{...callStatus.private_proxy,state,recovery_capable:true,
    reflected_audio_after_dispatch:true}});
  assert.match($("private-proxy-status").textContent, expected, state);
  assert.doesNotMatch($("private-proxy-status").textContent, /session|PCM|観測/);
}
control.receive({...callStatus,private_proxy:{...callStatus.private_proxy,state:"pending"}});
assert.match($("private-proxy-staged").textContent, /本文はこの画面では確認できません/);
assert.equal($("private-proxy-hold").textContent, "発話の保留を再要求");
assert.doesNotMatch($("private-proxy-staged").textContent, /fixture A/);
assert.equal($("private-proxy-send").disabled, true, "unknown pending content cannot be sent blindly");
control.receive({...callStatus,private_proxy:{...callStatus.private_proxy,state:"reviewing",media_sent:true,
  recovery_capable:true,reflected_audio_after_dispatch:true,uncertain:true}});
assert.match($("private-proxy-status").textContent, /一部を送出.*聴取・了承は未確認.*送出状況は不明.*取り消せません/);
control.receive({...callStatus,private_proxy:{...callStatus.private_proxy,state:"uncertain",uncertain:true,recovery_capable:false}});
assert.match($("private-proxy-status").textContent, /取消結果は未確認.*AIから相手への音声は保留中.*通常の音声は自動再開できません/);
assert.equal(($("private-proxy-status").textContent.match(/自動再開できません/g) || []).length, 1);
assert.equal($("private-proxy-hold").textContent, "発話の保留を再要求");
control.receive(callStatus);
$("private-proxy-input").value = "fixture A"; $("private-proxy-input").oninput();
$("private-proxy-stage").click();
assert.equal(control.sent.at(-1).action, "proxy-stage");
assert.equal(control.sent.at(-1).revision, 0);
assert.equal(control.sent.at(-1).text, "fixture A");
assert.equal($("private-proxy-input").disabled, true);
assert.match($("journey-next").textContent, /AIへの指示は指示欄で状態を確認/);
assert.doesNotMatch($("journey-next").textContent, /AIに指示できます/);
control.receive({type:"result",ok:true});
control.receive({...callStatus,private_proxy:{selected:true,available:true,revision:1,state:"pending",uncertain:false}});
assert.equal($("private-proxy-staged").hidden, false);
assert.match($("private-proxy-staged").textContent, /fixture A/);
assert.equal($("private-proxy-send").textContent, "保留中の指示を送る");
$("private-proxy-cancel").click();
assert.equal(control.sent.at(-1).action, "proxy-cancel");
assert.equal(control.sent.at(-1).revision, 1);
assert.equal(Object.hasOwn(control.sent.at(-1), "text"), false);
control.receive({type:"result",ok:true});
control.receive({...callStatus,private_proxy:{selected:true,available:true,revision:2,state:"cancelled",uncertain:false}});
assert.equal($("private-proxy-staged").hidden, true);
assert.doesNotMatch($("private-proxy-staged").textContent, /fixture A/);
$("private-proxy-input").value = "fixture B"; $("private-proxy-input").oninput();
// v0.2.18: the charge is shown in the panel before anything is sent, and the
// first send from this browser asks once; only the second press sends.
assert.match($("private-proxy-cost").textContent, /^送ると、この内容と必要な会話文字がOpenAI（Responses）へ送られ、別に料金がかかります/);
assert.equal($("private-proxy-send").textContent, "指示を送る");
const sentBeforeConfirm = control.sent.length;
$("private-proxy-send").click();
assert.equal(control.sent.length, sentBeforeConfirm, "the first press only shows the charge");
assert.equal($("private-proxy-send").textContent, "料金に同意して送る");
assert.match($("private-proxy-cost").textContent, /^初回だけ確認します。送ると.*OpenAI（Responses）へ送られ、別に料金がかかります/);
assert.equal($("private-proxy-cost").classList.contains("confirming"), true);
$("private-proxy-send").click();
assert.equal(control.sent.at(-1).action, "proxy-send");
assert.equal($("private-proxy-cost").classList.contains("confirming"), false);
assert.equal(control.sent.at(-1).revision, 2);
assert.equal(control.sent.at(-1).text, "fixture B");
control.receive({type:"result",ok:true});
{
  // v0.2.18: the panel needs no choice before the call. A call that cannot
  // offer it says why in one line: Gemini, or a setup without Responses.
  control.receive(callStatus);
  assert.equal($("private-proxy").hidden, false);
  assert.equal($("private-proxy-input").disabled, false);
  const unavailable = {...callStatus,
    private_proxy:{selected:false,available:false,revision:null,state:"unavailable",uncertain:false}};
  $("api-provider").value = "gemini";
  control.receive(unavailable);
  assert.equal($("private-proxy").hidden, true);
  assert.match($("journey-next").textContent, /Geminiでは文字による代弁を使えません。/);
  $("api-provider").value = "openai";
  control.receive(unavailable);
  assert.equal($("private-proxy").hidden, true);
  assert.match($("journey-next").textContent, /この設定（用件の整理なし等）では文字による代弁を使えません。/);
  control.receive(callStatus);
}
control.receive({...callStatus,state:"human",binding:{...callStatus.binding,owner:"human"},
  private_proxy:{selected:true,available:false,revision:null,state:"frozen",uncertain:false}});
assert.equal($("private-proxy-input").disabled, true);
assert.equal($("private-proxy-input").value, "");
assert.doesNotMatch($("private-proxy-staged").textContent, /fixture A|fixture B/);
assert.match($("private-proxy-status").textContent, /停止/);
assert.match($("journey-state").textContent, /音声が切断/);
control.receive({...callStatus,state:"human",binding:{...callStatus.binding,owner:"human"},
  human:{...callStatus.human,ready:true},private_proxy:{available:false,revision:null,state:"frozen",uncertain:false}});
assert.match($("journey-state").textContent, /自分で対応中/);
control.receive(callStatus); // A late AI-owned status cannot undo a human handoff.
assert.equal($("private-proxy-input").disabled, true);
assert.equal(vm.runInNewContext("lastStatus.binding.owner", context), "human");
// A pending preparation or an inconsistent available flag cannot override the
// authoritative selection for this call, including later legacy snapshots.
setup.receive({type:"setup",action:"prepare",ok:true,phase:"prepared",private_proxy_selected:true});
const unselectedAfterPrepare = {...callStatus,binding:{...callStatus.binding,call_record_id:"fixture-authoritative-false"},
  private_proxy:{selected:false,available:true,revision:0,state:"idle",uncertain:false}};
control.receive(unselectedAfterPrepare);
assert.equal($("private-proxy").hidden, true);
assert.equal($("private-proxy-input").disabled, true);
control.receive({...unselectedAfterPrepare,private_proxy:{available:true,revision:0,state:"idle",uncertain:false}});
assert.equal($("private-proxy").hidden, true, "an absent later flag must not erase the current call's authoritative false");
assert.equal($("private-proxy-input").disabled, true);
// Legacy status without selected still shows a selected preparation that fails.
setup.receive({type:"setup",action:"prepare",ok:true,phase:"prepared",private_proxy_selected:true});
control.receive({...callStatus,binding:{...callStatus.binding,call_record_id:"fixture-selected-unavailable"},
  private_proxy:{available:false,revision:null,state:"unavailable",uncertain:false}});
assert.equal($("private-proxy").hidden, false);
assert.equal($("private-proxy-input").disabled, true);
assert.match($("private-proxy-status").textContent, /利用できません/);
$("api-private-proxy").checked = true;
setup.receive({type:"setup",action:"prepare",ok:true,phase:"prepared",private_proxy_selected:true});
setup.receive({type:"setup",action:"cancel",ok:true,phase:"idle",key_state:"saved"});
assert.equal($("api-private-proxy").checked, false);
control.receive({...callStatus,binding:{...callStatus.binding,call_record_id:"fixture-after-cancel"},
  private_proxy:{available:false,revision:null,state:"unavailable",uncertain:false}});
assert.equal($("private-proxy").hidden, true, "cancel must not leak a prior selection");
control.receive(idleStatus);
$("beginner-start").click();
assert.equal($("beginner-terms").checked, false);
assert.equal($("beginner-cost").checked, false);
$("beginner-terms").checked = true; $("beginner-terms").dispatch("input");
$("beginner-cost").checked = true; $("beginner-cost").dispatch("input");
$("beginner-confirm-start").click();
assert.equal(setup.sent.at(-1).settings.private_proxy, false);
setup.receive({type:"setup",action:"prepare",ok:true,phase:"prepared",private_proxy_selected:true});
setup.receive({type:"setup",action:"prepare",ok:false,phase:"idle",key_state:"saved"});
assert.equal($("api-private-proxy").checked, false, "failed preparation must not retain private consent");
control.receive({...callStatus,binding:{...callStatus.binding,call_record_id:"fixture-after-failed-prepare"},
  private_proxy:{available:false,revision:null,state:"unavailable",uncertain:false}});
assert.equal($("private-proxy").hidden, true, "failed preparation must not leak a prior selection");
$("api-private-proxy").checked = true;
setup.receive({type:"setup",action:"prepare",ok:true,phase:"prepared",private_proxy_selected:true});
setup.close();
assert.equal($("api-start").disabled, true);
assert.equal($("api-external-cost-confirmed").checked, false);
assert.equal($("api-private-proxy").checked, false);
control.receive({...callStatus,binding:{...callStatus.binding,call_record_id:"fixture-after-disconnect"},
  private_proxy:{available:false,revision:null,state:"unavailable",uncertain:false}});
assert.equal($("private-proxy").hidden, true, "disconnected setup must not leak a prior selection");

// A fresh page has no retained JavaScript variables or form choices. It restores
// an unavailable selected call from the incoming console's status alone.
const reloaded = createFixtureDocument(), reloadSocketStart = Socket.instances.length;
const reloadContext = {...context, document:reloaded.document, window:{addEventListener() {}}};
vm.runInNewContext(script, reloadContext, {filename:"app-reloaded.js",timeout:5000});
const reloadSockets = Socket.instances.slice(reloadSocketStart);
const reloadSetup = reloadSockets.find(socket => socket.url.endsWith("/setup"));
const reloadControl = reloadSockets.find(socket => socket.url.endsWith("/control"));
reloadSetup.receive({type:"ready",token:"fixture-reloaded",phase:"running",private_proxy_selected:false});
reloadControl.onopen();
reloadControl.receive({...callStatus,binding:{...callStatus.binding,call_record_id:"fixture-reloaded-selected"},
  private_proxy:{selected:true,available:false,revision:null,state:"unavailable",uncertain:false}});
assert.equal(reloaded.elements.get("private-proxy").hidden, false);
assert.equal(reloaded.elements.get("private-proxy-input").disabled, true);
assert.match(reloaded.elements.get("private-proxy-status").textContent, /利用できません/);
reloadControl.receive({...unavailableCall,binding:{...unavailableCall.binding,call_record_id:"fixture-reloaded-unselected"}});
assert.equal(reloaded.elements.get("private-proxy").hidden, true);
reloadControl.receive({...callStatus,binding:{owner:"ai"},
  private_proxy:{selected:true,available:true,revision:0,state:"idle",uncertain:false}});
assert.equal(reloaded.elements.get("private-proxy").hidden, true, "selection requires a valid call identity");
assert.equal(reloaded.elements.get("private-proxy-input").disabled, true);
reloadSetup.receive({type:"setup",action:"prepare",ok:true,phase:"prepared",private_proxy_selected:true});
reloadControl.close();
assert.equal(vm.runInNewContext("pendingProxySelection", reloadContext), false, "control disconnect clears pending selection");
assert.equal(setup.sent.filter(message => message.action === "start").length, 2);
assert(!setup.sent.some(message => message.action === "reconcile-budget"));

// A public stage acknowledgement binds the displayed text and the empty-text
// send to the same call, owner and revision. A fresh unknown pending state is
// never sent merely because the backend says it has pending text.
{
  const f = createFixtureDocument(), start = Socket.instances.length;
  // This browser already confirmed the charge once: it is not asked again.
  const page = {...context,document:f.document,window:{addEventListener() {}},
    localStorage:{getItem(key) { return key === "denwamate.proxyCostConfirmed" ? "1" : null; }, setItem() {}}};
  vm.runInNewContext(script,page,{filename:"app-private-staged-send.js",timeout:5000});
  const sockets = Socket.instances.slice(start), controlPage = sockets.find(s => s.url.endsWith("/control"));
  const setupPage = sockets.find(s => s.url.endsWith("/setup")), el = id => f.elements.get(id);
  setupPage.receive({type:"ready",token:"fixture",phase:"running"});
  controlPage.onopen();
  const status = {...callStatus,binding:{...callStatus.binding,call_record_id:"fixture-owned-stage"}};
  controlPage.receive(status);
  el("private-proxy-input").value = "独立架空の指示"; el("private-proxy-input").oninput();
  el("private-proxy-stage").click();
  assert.equal(controlPage.sent.at(-1).action, "proxy-stage");
  controlPage.receive({type:"result",ok:true});
  controlPage.receive({...status,private_proxy:{...status.private_proxy,revision:1,state:"pending"}});
  assert.match(el("private-proxy-staged").textContent, /独立架空の指示/);
  assert.equal(el("private-proxy-send").textContent, "保留中の指示を送る");
  el("private-proxy-send").click();
  assert.equal(controlPage.sent.at(-1).action, "proxy-send");
  assert.equal(controlPage.sent.at(-1).text, "");
  assert.equal(controlPage.sent.at(-1).revision, 1);
  controlPage.receive({type:"result",ok:true});
  controlPage.receive({...status,binding:{...status.binding,call_record_id:"other-owner-fixture"},
    private_proxy:{...status.private_proxy,revision:1,state:"pending"}});
  assert.equal(el("private-proxy-send").disabled, true);
  assert.doesNotMatch(el("private-proxy-staged").textContent, /独立架空の指示/);
}

// A fresh page must recover the captured browser caller mode in either socket
// arrival order, but must not invent it for a native external-PCM call.
for (const setupFirst of [true, false]) {
  const fixture = createFixtureDocument(), firstSocket = Socket.instances.length;
  let microphoneRequests = 0;
  const page = {...context,document:fixture.document,window:{addEventListener() {}},
    navigator:{mediaDevices:{getUserMedia() { microphoneRequests++; throw new Error("unexpected microphone"); }}}};
  vm.runInNewContext(script,page,{filename:"app-browser-mode-reload.js",timeout:5000});
  const sockets = Socket.instances.slice(firstSocket);
  const setupPage = sockets.find(socket => socket.url.endsWith("/setup"));
  const controlPage = sockets.find(socket => socket.url.endsWith("/control"));
  const el = id => fixture.elements.get(id);
  const ready = {type:"ready",token:"reload-fixture",phase:"running",browser_audio_selected:true};
  const waiting = {...callStatus,binding:{...callStatus.binding,call_record_id:"fixture-waiting-mic"},
    external_caller:{available:true,ready:false,counts:{}}};
  controlPage.onopen();
  if (setupFirst) { setupPage.receive(ready); controlPage.receive(waiting); }
  else { controlPage.receive(waiting); setupPage.receive(ready); }
  assert.equal(el("beginner-mic").hidden, false);
  assert.equal(el("beginner-mic").disabled, false);
  assert.equal(el("caller-microphone").disabled, false);
  assert.match(el("journey-next").textContent, /このPCのマイクを準備する/);
  el("api-source").value = "external-pcm"; // Editing the later form cannot relabel the captured call.
  setupPage.receive({type:"setup",action:"status",ok:true,phase:"running",browser_audio_selected:true});
  assert.equal(el("beginner-mic").hidden, false);
  el("api-source").value = "browser-pcm";
  setupPage.receive({type:"setup",action:"status",ok:true,phase:"running",browser_audio_selected:false});
  assert.equal(el("beginner-mic").hidden, true);
  assert.equal(el("caller-microphone").disabled, true);
  assert.equal(microphoneRequests, 0);
  assert.equal(setupPage.sent.filter(message => message.action !== "status").length, 0);
}

// Saved means all received AI-segment fragments, not unrecorded human speech.
const coverageGap = {boundary:"handoff-attempt",route:"confirmed",started_at:"2026-11-15T23:48:59.123456+00:00",
  ended_at:"2026-11-16T00:05:01+00:00"};
const savedCoverage = {completeness:"incomplete",human_gap:coverageGap};
const coverageCall = {...callStatus,binding:{...callStatus.binding,call_record_id:"fixture-coverage-call",owner:"human"}};
control.receive({...coverageCall,state:"ended",target_attached:false,
  history_save:"saved",transcript_save:"saved",transcript_coverage:savedCoverage,summary:{channel_observation:{ended:true},end_reason:"fixture",
    old_ai_gated:true,ai_finalization:"closed",fields:idleStatus.fields,identifiers:{call_record_id:"fixture-coverage-call"}}});
assert.match($("beginner-transcript").textContent, /AI区間で受信した会話文字は保存済み/);
assert.match($("beginner-transcript").textContent, /通話全体の会話文字は不完全.*有人区間の会話文字は未取得/);
assert.match($("beginner-transcript").textContent, /切替要求の観測 2026\/11\/16 08:48:59（日本時間・JST）/);
assert.match($("beginner-transcript").textContent, /終話処理の観測 2026\/11\/16 09:05:01（日本時間・JST）/);
assert.match($("beginner-transcript").textContent, /実際の切替・終話時刻とは限りません/);
assert.equal(coverageGap.started_at, "2026-11-15T23:48:59.123456+00:00");
assert.equal(coverageGap.ended_at, "2026-11-16T00:05:01+00:00");
assert.doesNotMatch($("beginner-transcript").textContent, /会話全文の記録は保存済み/);
control.receive({...coverageCall,state:"ended",target_attached:false,history_save:"saved",transcript_save:"saved",
  transcript_coverage:{completeness:"unknown",human_gap:{...coverageGap,route:"unconfirmed",started_at:undefined,ended_at:undefined}},
  summary:{channel_observation:{ended:true},end_reason:"fixture",fields:idleStatus.fields,identifiers:{call_record_id:"fixture-coverage-call"}}});
assert.match($("beginner-transcript").textContent, /切替要求の観測 確認できません \/ 終話処理の観測 確認できません/);
assert.doesNotMatch($("beginner-transcript").textContent, /undefined|終話処理前/);
control.receive({...coverageCall,state:"human",history_save:"saving",transcript_save:"open",
  transcript_coverage:{completeness:"incomplete",human_gap:{...coverageGap,ended_at:null}}});
assert.match($("beginner-transcript").textContent, /終話処理前/);
control.receive({...coverageCall,state:"ended",target_attached:false,
  history_save:"saved",transcript_save:"saved",summary:{channel_observation:{ended:true},end_reason:"fixture",
    old_ai_gated:true,ai_finalization:"closed",fields:idleStatus.fields,identifiers:{call_record_id:"fixture-coverage-call"}}});
assert.match($("beginner-transcript").textContent, /通話全体の会話文字が完全かは未確認/);
assert.match($("beginner-transcript").textContent, /有人交代した場合、その後の会話文字は未取得/);
assert.match(html, /有人交代後の会話は記録されません/);
const processingObservation = {version:1,availability:"observed",
  counts:{pending_created:2,proposal_rejected:1,proposal_applied:0},
  rejections:{evidence_ambiguous:1},pending_reasons:{evidence_wait:2},
  saturated:false, private_payload:"fixture-do-not-display"};
control.receive({...coverageCall,state:"ended",target_attached:false,history_save:"saved",transcript_save:"saved",
  delegation_observation:processingObservation,
  summary:{channel_observation:{ended:true},end_reason:"fixture",old_ai_gated:true,ai_finalization:"closed",
    fields:idleStatus.fields,identifiers:{call_record_id:"fixture-coverage-call"}}});
assert.match($("reception-diagnostic").textContent, /保留 2件、拒否 1件、適用 0件/);
assert.match($("reception-diagnostic").textContent, /根拠が複数に一致/);
assert.match($("reception-diagnostic").textContent, /現在の各項目の状態や保存成功とは別/);
assert.doesNotMatch($("reception-diagnostic").textContent, /fixture-do-not-display/);
assert.doesNotMatch($("reception-note").textContent, /保留 2件|拒否 1件/);
assert.match($("beginner-field-guidance").textContent, /未取得・確認待ち.*人が確認.*訂正できません/);
assert.doesNotMatch($("beginner-save").textContent, /未取得または確認待ち/);
control.receive({...coverageCall,binding:null,state:"ended",target_attached:false,history_save:"saved",transcript_save:"saved",
  delegation_observation:processingObservation,
  summary:{channel_observation:{ended:true},end_reason:"fixture",old_ai_gated:true,ai_finalization:"closed",
    fields:idleStatus.fields,identifiers:{call_record_id:"fixture-coverage-call"}}});
assert.match($("reception-diagnostic").textContent, /処理理由は記録されていないか、この画面では未確認/);
assert.doesNotMatch($("reception-diagnostic").textContent, /保留 2件/);
vm.runInNewContext("pendingProxySelection = true", context);
control.close();
assert.equal(vm.runInNewContext("pendingProxySelection", context), false);
// The real beginner entry uses the normal server projection after the old
// cutoff, even when the old trial projection says the three grants are spent.
let normalCapture;
{
  const fixture = createFixtureDocument(), firstSocket = Socket.instances.length;
  let microphoneRequests = 0;
  const page = {...context, document:fixture.document, window:{addEventListener() {}},
    navigator:{mediaDevices:{getUserMedia() { microphoneRequests++; throw new Error("unexpected microphone"); }}}};
  vm.runInNewContext(script, page, {filename:"app-normal-after-expiry.js", timeout:5000});
  vm.runInNewContext("Date.now = () => Date.parse('2026-11-18T00:00:00Z')", page);
  const sockets = Socket.instances.slice(firstSocket);
  const setupPage = sockets.find(socket => socket.url.endsWith("/setup"));
  const controlPage = sockets.find(socket => socket.url.endsWith("/control"));
  const el = id => fixture.elements.get(id);
  const normal = {mode:"browser-user-operation",allowed:true,reason:"user_confirmation",monetary_cap_guaranteed:false};
  setupPage.receive({type:"ready",token:"normal-fixture",phase:"idle",key_state:"saved",test_backend:false,
    budget:{mode:"external-self-confirmation",allowed:false,reason:"price_expired"},browser_user_budget:normal});
  controlPage.onopen(); controlPage.receive(idleStatus);
  assert.match(el("beginner-call-conditions").textContent, /通常利用では会話時間・応答回数の上限を設けません/);
  assert.doesNotMatch(el("beginner-call-conditions").textContent, /300秒|420秒/);
  assert.match(el("beginner-expiry").textContent, /有料.*アプリ外.*金額上限を保証しません/);
  assert.doesNotMatch(el("beginner-expiry").textContent, /期限|2026/);
  assert.doesNotMatch(el("beginner-cost-text").textContent, /30 USD|確認しました/);
  // v0.2.18: nothing to choose beforehand; the note says what a proxy instruction
  // sends and costs, or why it cannot be used (Gemini).
  assert(!fixture.elements.has("beginner-proxy") && !fixture.elements.has("phone-proxy"));
  el("api-provider").value = "gemini"; el("api-provider").onchange();
  assert.match(el("beginner-proxy-note").textContent, /Geminiでは文字による代弁を使えません/);
  assert.match(el("phone-proxy-note").textContent, /Geminiのスマホ受付では文字による代弁を使えません/);
  el("api-provider").value = "openai"; el("api-provider").onchange();
  el("beginner-start").click();
  assert.equal(el("beginner-confirm-start").disabled, true);
  el("beginner-terms").checked = true; el("beginner-terms").dispatch("input");
  assert.equal(el("beginner-confirm-start").disabled, true);
  el("beginner-cost").checked = true; el("beginner-cost").dispatch("input");
  assert.equal(el("beginner-confirm-start").disabled, false);
  el("beginner-confirm-start").click();
  const prepare = setupPage.sent.at(-1);
  assert.equal(prepare.action, "prepare");
  assert.equal(prepare.settings.budget_mode, "browser-user-operation");
  assert.equal(prepare.settings.external_cost_confirmed, true);
  assert.equal(prepare.settings.external_audio_consent, true);
  assert.equal(prepare.settings.private_proxy, false);
  assert.equal(setupPage.sent.filter(x => x.action === "start").length, 0);
  setupPage.receive({type:"setup",action:"prepare",ok:true,phase:"prepared",
    preparation_nonce:"normal-nonce",browser_audio_selected:true,budget:normal});
  const start = setupPage.sent.at(-1);
  assert.equal(start.action, "start");
  assert.equal(start.nonce, "normal-nonce");
  assert.equal(setupPage.sent.filter(x => x.action === "start").length, 1);
  assert.equal(microphoneRequests, 0);
  normalCapture = {prepare, start};
  setupPage.receive({type:"setup",action:"start",ok:true,phase:"running",run_nonce:"normal-nonce",budget:normal});
  assert.match(el("beginner-call-conditions").textContent, /通常利用では会話時間・応答回数の上限を設けません/);
  const preparing = {...callStatus,state:"starting",target_attached:false,fields:idleStatus.fields,
    private_proxy:{selected:false,available:false,revision:null,state:"unavailable",uncertain:false},
    external_caller:{available:true,ready:false,counts:{}},transcript:null,summary:null};
  controlPage.receive(preparing);
  assert.equal(fixture.document.body.dataset.precall, "true");
  assert.equal(fixture.document.body.dataset.emptyPrecall, "true");
  assert.equal(el("beginner-mic").hidden, false);
  assert.match(css, /body\[data-view="reception"\]\[data-empty-precall="true"\] #call-panel\s*\{\s*display:none/);
  controlPage.receive({...preparing,fields:{...preparing.fields,purpose:"確認待ち: 架空の用件"}});
  assert.equal(fixture.document.body.dataset.emptyPrecall, "false", "received reception remains visible");
  const transcript = {call_record_id:preparing.binding.call_record_id,connection_generation:preparing.binding.connection_generation,
    revision:1,fragments:[{speaker:"caller",ai_segment_id:"fictional",arrival_sequence:1,text:"架空の会話"}]};
  controlPage.receive({...preparing,transcript});
  assert.equal(fixture.document.body.dataset.emptyPrecall, "false", "received transcript remains visible");
  controlPage.receive({...preparing,transcript:{...transcript,revision:2,fragments:[],received_count:1,late_count:0}});
  assert.equal(fixture.document.body.dataset.emptyPrecall, "false", "previously received content is not treated as an empty transcript");
  controlPage.receive({...preparing,fields:{...preparing.fields,name:undefined}});
  assert.equal(fixture.document.body.dataset.emptyPrecall, "false", "unknown reception is not treated as empty");
  const deadMedia = {...callStatus,state:"mock-ai",handoff:"未要求",
    asterisk:false,rust:false,target_attached:true};
  controlPage.receive(deadMedia);
  assert.equal(el("journey-state").textContent, "応対の状態を確認してください");
  assert.equal(el("mode-tag").textContent, el("journey-state").textContent);
  assert.match(el("journey-next").textContent, /会話を終える.*通常の終話ができない時.*安全停止を要求.*終了は別に確認/);
  assert.equal(el("stop").disabled, false);
  assert.equal(fixture.document.body.dataset.showEmergency, "true");
  // Continue the actual beginner start through a fault with both owned child
  // processes exited. A separate control socket must send the same binding.
  const deadTarget = {...callStatus,state:"handoff-failed",handoff:"受付凍結未確認・AI停止を維持",
    asterisk:false,rust:false,target_attached:true};
  controlPage.receive(deadTarget);
  assert.match(el("journey-next").textContent, /自動復帰しません.*会話を終える.*終了を要求.*通常の終話ができない時.*安全停止を要求.*終了は別に確認/);
  assert.doesNotMatch(el("journey-next").textContent, /試験停止/);
  assert.equal(el("activity-detail").textContent, el("journey-next").textContent);
  assert.equal(el("stop").disabled, false);
  assert.equal(fixture.document.body.dataset.showEmergency, "true");
  const beforeStopSockets = Socket.instances.length;
  el("stop").click();
  assert.equal(Socket.instances.length, beforeStopSockets + 1);
  const stopSocket = Socket.instances.at(-1);
  stopSocket.onopen();
  assert.deepEqual(stopSocket.sent[0], {action:"stop",...deadTarget.binding});
  stopSocket.receive({type:"result",ok:true});
  controlPage.receive({...deadTarget,state:"fault"});
  assert.equal(el("stop").disabled, false, "an attached target remains stoppable even in a fault state");
  assert.equal(fixture.document.body.dataset.showEmergency, "true");
  assert.equal(el("beginner-stop").hidden, false);
  assert.equal(el("beginner-stop").textContent, "会話を終える");
  el("beginner-stop").click();
  assert.deepEqual(controlPage.sent.at(-1), {action:"hangup",...deadTarget.binding});
  controlPage.receive({type:"result",action:"hangup",ok:true});
  controlPage.receive({...deadTarget,target_attached:false});
  assert.match(el("journey-next").textContent, /操作対象を確認できない.*接続先で状態を確認/);
  assert.doesNotMatch(el("journey-next").textContent, /安全停止を要求/);
  assert.equal(el("stop").disabled, true);
  assert.equal(el("hangup").disabled, true);
  assert.equal(fixture.document.body.dataset.detachedIncoming, "true");
  assert.match(el("journey-next").textContent, /未保存の内容を保全/);
  el("stop").click();
  assert.equal(Socket.instances.length, beforeStopSockets + 1);
  controlPage.receive({...deadTarget,target_attached:undefined});
  assert.equal(el("stop").disabled, true);

  controlPage.receive({...callStatus,state:"ended",target_attached:false,history_save:"saved",transcript_save:"saved",
    summary:{channel_observation:{ended:true},end_reason:"reception-complete",
      identifiers:{call_record_id:"fixture-private-call"},fields:idleStatus.fields}});
  const sentBeforeRearm = setupPage.sent.length;
  setupPage.receive({type:"setup",action:"status",ok:true,phase:"idle",key_state:"saved",budget:normal,browser_user_budget:normal,
    rearmed_binding:{call_record_id:"old-call",connection_generation:6}});
  assert.equal(el("beginner-start").hidden, true, "a stale rearm must not release the current result");
  assert.doesNotMatch(el("journey-state").textContent, /次の会話を始められます/);
  setupPage.receive({type:"setup",action:"status",ok:true,phase:"idle",key_state:"saved",budget:normal,browser_user_budget:normal,
    rearmed_binding:{call_record_id:"fixture-private-call",connection_generation:7}});
  assert.match(el("journey-state").textContent, /次の会話を始められます/);
  assert.equal(el("beginner-start").hidden, false);
  assert.equal(el("beginner-start").disabled, false);
  assert.equal(el("beginner-results").hidden, false);
  assert.equal(el("beginner-terms").checked, false);
  assert.equal(el("beginner-cost").checked, false);
  controlPage.receive({...callStatus,state:"ended",target_attached:false,history_save:"failed",transcript_save:"saved",
    summary:{channel_observation:{ended:true},end_reason:"reception-complete",
      identifiers:{call_record_id:"fixture-private-call"},fields:idleStatus.fields}});
  assert.equal(el("beginner-start").hidden, true, "rearm must not release a conflicting unsaved result");
  assert.equal(fixture.document.body.dataset.rearmed, "false");
  el("beginner-results").click();
  assert.equal(el("beginner-result-collapse").hidden, true);
  controlPage.receive({...callStatus,state:"fault",target_attached:false,history_save:"saved",transcript_save:"saved",
    summary:{channel_observation:{ended:false},end_reason:"end-unconfirmed",
      identifiers:{call_record_id:"fixture-private-call"},fields:idleStatus.fields}});
  assert.equal(el("beginner-start").hidden, true, "rearm must not release an unconfirmed end");
  assert.equal(fixture.document.body.dataset.rearmed, "false");
  assert.equal(el("beginner-result-collapse").hidden, true);
  assert.equal(fixture.document.body.dataset.journeyTone, "warning");
  assert.equal(el("beginner-result").dataset.tone, "warning");
  controlPage.receive({...callStatus,state:"ended",target_attached:false,history_save:"saved",transcript_save:"saved",
    summary:{channel_observation:{ended:true},end_reason:"reception-complete",
      identifiers:{call_record_id:"fixture-private-call"},fields:idleStatus.fields}});
  assert.equal(el("beginner-start").hidden, false);
  assert.equal(el("beginner-result").hidden, false);
  el("beginner-result-collapse").click();
  el("beginner-results").click();
  assert.equal(el("beginner-result").hidden, false);
  assert.equal(fixture.document.body.dataset.journeyTone, "success");
  assert.equal(el("beginner-result-collapse").hidden, false);
  el("beginner-result-collapse").click();
  assert.equal(el("beginner-result").hidden, true);
  assert.equal(fixture.document.body.dataset.rearmed, "true");
  assert.equal(el("beginner-results").hidden, false);
  assert.equal(el("beginner-start").disabled, false);
  assert.match(el("journey-next").textContent, /受付結果を見る/);
  controlPage.receive({...callStatus,binding:{...callStatus.binding,connection_generation:6},state:"mock-ai"});
  assert.equal(el("beginner-result").hidden, true, "a stale generation must not reopen or replace the result");
  assert.match(el("journey-state").textContent, /次の会話を始められます/);
  el("beginner-results").click();
  assert.equal(el("beginner-result").hidden, false);
  assert.equal(el("beginner-results").hidden, true);
  assert.equal(setupPage.sent.length, sentBeforeRearm, "rearming must not start or prepare another call");
  assert.equal(setupPage.sent.filter(x => x.action === "start").length, 1);
  assert.equal(microphoneRequests, 0);
  controlPage.receive({...callStatus,state:"fault",target_attached:false,history_save:"saved",transcript_save:"saved",
    summary:{channel_observation:{ended:true},end_reason:"media-fault",
      identifiers:{call_record_id:"fixture-private-call"},fields:idleStatus.fields}});
  assert.match(el("journey-state").textContent, /次の会話を始められます/);
  assert.match(el("journey-next").textContent, /媒体障害.*保存と回収は確認済み/);
  assert.equal(el("beginner-start").hidden, false);
  assert.equal(el("beginner-result").hidden, false);
  assert.equal(el("beginner-results").hidden, true);
  assert.equal(setupPage.sent.length, sentBeforeRearm);
  assert.equal(microphoneRequests, 0);
  if (process.env.DENWAMATE_UI_NORMAL_PROJECTIONS) {
    const projections = JSON.parse(process.env.DENWAMATE_UI_NORMAL_PROJECTIONS);
    assert(projections.length >= 4, "public start, running, stop and finish replies are required");
    const starts = setupPage.sent.filter(x => x.action === "start").length;
    for (const projection of projections) {
      setupPage.receive({type:"setup",action:"status",ok:true,...projection});
      assert.equal(projection.budget.mode, "browser-user-operation");
      assert.match(el("beginner-expiry").textContent, /有料.*アプリ外.*金額上限を保証しません/);
      assert.doesNotMatch(el("beginner-expiry").textContent, /期限|2026/);
      for (const id of ["beginner-cost-text", "api-cost-text"]) {
        assert.match(el(id).textContent, /今回の接続に同意/);
        assert.doesNotMatch(el(id).textContent, /30 USD|確認しました/);
      }
    }
    assert.equal(setupPage.sent.filter(x => x.action === "start").length, starts);
    assert.equal(microphoneRequests, 0);
    // The public projections end in finished state and belong to another
    // synthetic run. Restore this fixture's own rearmed setup before testing
    // its result-collapse and next-confirmation controls below.
    setupPage.receive({type:"setup",action:"status",ok:true,phase:"idle",key_state:"saved",
      budget:normal,browser_user_budget:normal,
      rearmed_binding:{call_record_id:"fixture-private-call",connection_generation:7}});
  }
  el("beginner-result-collapse").click();
  el("beginner-start").click();
  assert.equal(el("beginner-confirm").hidden, false);
  assert.equal(el("beginner-confirm-start").disabled, true);
  assert.equal(setupPage.sent.length, sentBeforeRearm, "opening confirmation must not prepare or start");
  assert.equal(microphoneRequests, 0);
}
if (process.argv[2] === "--emit-normal")
  console.log("NORMAL_CAPTURE=" + JSON.stringify(normalCapture));
console.log("PASS: external confirmation, beginner sideband isolation and separate bound stage/cancel/replacement; no network or audio.");
if (process.argv[2] === "--emit-beginner")
  console.log("BEGINNER_CAPTURE=" + JSON.stringify({prepare: beginnerPrepare, start: beginnerStart}));


// Local-only synthetic projection: saving states, explicit clipboard use and
// detached targets are independent. No real clipboard or service is used.
const customerResultCheck = (async () => {
  const f = createFixtureDocument(), start = Socket.instances.length, copies = [];
  let rejectCopy = false, legacy = "[]", legacyWrites = 0;
  const clipboard = {writeText:async text => { if (rejectCopy) throw new Error("denied"); copies.push(text); }};
  const page = {...context,document:f.document,window:{addEventListener() {}},
    localStorage:{getItem() { return legacy; },setItem(_key,value) { legacy=value; legacyWrites++; }},
    navigator:{clipboard,mediaDevices:{getUserMedia() { throw new Error("unexpected microphone"); }}},
    fetch:async () => ({ok:true,json:async () => ({records:[],last_write_status:"none"})})};
  vm.runInNewContext(script,page,{filename:"app-customer-result-regression.js",timeout:5000});
  const setupPage = Socket.instances.slice(start).find(s => s.url.endsWith("/setup"));
  const callPage = Socket.instances.slice(start).find(s => s.url.endsWith("/control"));
  const el = id => f.elements.get(id);
  setupPage.receive({type:"ready",token:"copy-fixture",phase:"finished",key_state:"saved",
    budget:{mode:"browser-user-operation",allowed:true}});
  callPage.onopen();
  const fields = {name:"確認済み: 架空の桜",purpose:"確認待ち: 架空の資料相談",callback:"辞退"};
  const call = {...idleStatus,entrypoint:"incoming",incoming_mode:"live",state:"ended",fields,
    binding:{call_record_id:"copy-fixture",connection_generation:1,owner:"ai"},
    summary:{channel_observation:{ended:true},end_reason:"fixture",fields,identifiers:{call_record_id:"copy-fixture"}}};
  const cases = [
    ["failed","failed",/保存に失敗/,/今回の保存は失敗/,/保存に失敗/],
    ["not-attempted","incomplete",/保存は開始されていません/,/今回の保存は未開始/,/保存未完了/],
    ["incomplete","not-attempted",/保存は未完了/,/今回の保存は未完了/,/保存未開始/],
    ["unknown","unknown",/保存状態は確認できません/,/今回の保存は未確認/,/保存状態は未確認/],
    ["saved","saved",/保存されました/,/保存内容を確認/,/保存済み/]
  ];
  for (const [history,transcript,receipt,button,conversation] of cases) {
    callPage.receive({...call,history_save:history,transcript_save:transcript});
    assert.match(el("beginner-save").textContent, receipt);
    assert.match(el("beginner-history").textContent, button);
    assert.match(el("beginner-transcript-brief").textContent, conversation);
    if (transcript === "saved")
      assert.doesNotMatch(el("result-copy-feedback").textContent, /未保存の会話文字/);
    else
      assert.match(el("result-copy-feedback").textContent, /未保存の会話文字.*閲覧できません/);
    const uncertain = history !== "saved" || transcript !== "saved";
    assert.equal(el("beginner-reset").disabled, uncertain);
    assert.equal(el("api-reset").disabled, uncertain);
    assert.equal(el("result-unsaved-review").hidden, !uncertain);
    if (uncertain) {
      const before = setupPage.sent.length;
      el("beginner-results").click();
      assert.equal(el("beginner-result-collapse").hidden, true);
      el("beginner-result-collapse").click();
      assert.equal(el("beginner-result").hidden, false, "unsaved results cannot be hidden via collapse");
      el("beginner-reset").click(); el("api-reset").click();
      assert.equal(setupPage.sent.length, before, "unsaved reset must not be sent without confirmation");
    }
    assert.equal(el("beginner-result").dataset.tone,
      history === "failed" || transcript === "failed" ? "error" : uncertain ? "warning" : "success");
    assert.equal(copies.length, 0, "rendering must not copy");
    assert.equal(legacyWrites, 0, "incoming result must not be relabeled as browser-only legacy history");
  }
  const active = {...call,state:"mock-ai",asterisk:true,rust:true,target_attached:true};
  page.activeFixture = active;
  assert.equal(vm.runInNewContext("incomingTargetStoppable(activeFixture)", page), true);
  assert.equal(vm.runInNewContext("incomingTargetStoppable({...activeFixture,asterisk:false,rust:false})", page), true);
  assert.equal(vm.runInNewContext("incomingTargetStoppable({...activeFixture,target_attached:false})", page), false);
  assert.equal(vm.runInNewContext("incomingTargetStoppable({...activeFixture,target_attached:undefined})", page), false);
  assert.equal(vm.runInNewContext("incomingTargetStoppable({...activeFixture,binding:{...activeFixture.binding,owner:'pending'}})", page), false);
  assert.equal(vm.runInNewContext("incomingTargetStoppable({...activeFixture,binding:{...activeFixture.binding,connection_generation:null}})", page), false);
  vm.runInNewContext('updateReceptionHistory({identifiers:{call_record_id:"fictional-mock"}}, "架空の模擬結果")', page);
  assert.equal(legacyWrites, 1, "legacy mock history remains available");
  // The internal footer note was removed in v0.2.8; no footer may claim storage.
  assert.equal(html.match(/<footer>.*<\/footer>/), null, "internal footer note removed");
  callPage.receive({...call,history_save:"failed",transcript_save:"failed"});
  await el("result-copy").onclick();
  assert.equal(copies.length, 1);
  assert.match(copies[0], /氏名: 相手が確認済み: 架空の桜/);
  assert.match(copies[0], /用件: 確認待ち: 架空の資料相談/);
  assert.match(copies[0], /折り返し先: 辞退/);
  assert.match(el("result-copy-feedback").textContent, /コピーしました.*会話文字は含まれず.*履歴への保存とは別/);
  assert.match(el("result-copy-feedback").textContent, /未保存の会話文字.*閲覧できません/);
  assert.equal(el("beginner-reset").disabled, true, "copying receipt fields is not transcript preservation");
  rejectCopy = true; await el("result-copy").onclick();
  assert.equal(copies.length, 1);
  assert.match(el("result-copy-feedback").textContent, /コピーできませんでした.*受付内容.*再コピー.*会話文字.*閲覧できません/);
  assert.equal(el("result-copy").textContent, "受付内容を再コピー");
  page.navigator.clipboard = undefined; await el("result-copy").onclick();
  assert.match(el("result-copy-feedback").textContent, /利用できません.*受付内容を控え.*未保存の会話文字.*閲覧できません/);
  assert.equal(el("beginner-reset").disabled, true);
  el("result-unsaved-ack").checked = true; el("result-unsaved-ack").dispatch("input");
  assert.equal(el("beginner-reset").disabled, false);
  // Changed content invalidates the prior acknowledgement.
  callPage.receive({...call,fields:{...fields,purpose:"確認待ち: 別の架空用件"},history_save:"failed",transcript_save:"failed"});
  assert.equal(el("result-unsaved-ack").checked, false);
  assert.equal(el("beginner-reset").disabled, true);
  el("result-unsaved-ack").checked = true; el("result-unsaved-ack").dispatch("input");
  el("beginner-reset").click();
  assert.equal(setupPage.sent.at(-1).action, "reset");
  setupPage.receive({type:"setup",action:"reset",ok:true,phase:"idle"});
  assert.equal(el("beginner-result").hidden, true);
  page.navigator.clipboard = clipboard; rejectCopy = false;
  callPage.receive({...call,history_save:"saved",transcript_save:"saved"});
  await el("result-copy").onclick();
  assert.match(el("result-copy-feedback").textContent, /コピーしました.*会話文字は含まれず/);
  assert.doesNotMatch(el("result-copy-feedback").textContent, /未保存の会話文字/);
  console.log("PASS: fictional result save states and explicit local-only copy outcomes.");
})();

// Exercise the history caller as well as the current-call projection above.
const historyCoverageCheck = (async () => {
  const fixture = createFixtureDocument();
  fixture.document.createElement = tag => {
    const el = new Element(tag); el.children = [];
    el.append = (...children) => el.children.push(...children);
    el.replaceChildren = (...children) => { el.children = children; };
    return el;
  };
  const list = fixture.elements.get("history-list");
  list.replaceChildren = (...children) => { list.children = children; };
  const record = {call_record_id:"fixture-history",observed_at:"fixture",source:"mock",end_status:"ended",
    end_reason:"fixture",snapshot:"terminal",fields:{name:{state:"missing"},purpose:{state:"pending",value:"架空"},
      callback:{state:"refused"}}};
  const data = {call_record_id:record.call_record_id,status:"saved",coverage:savedCoverage,fragments:[]};
  let historyResponse = {records:[],last_write_status:"none"}, historyReadFails = false, storageFails = false;
  let legacyRecords = [];
  const page = {...context,document:fixture.document,window:{addEventListener() {}},fixtureRecord:record,
    localStorage:{getItem() { if (storageFails) throw new Error("fixture unavailable"); return JSON.stringify(legacyRecords); }},
    fetch:async url => {
      if (url === "/reception-history") return historyReadFails ? {ok:false} : {ok:true,json:async () => historyResponse};
      assert.equal(url, "/reception-transcript/fixture-history"); return {ok:true,json:async () => data};
    }};
  vm.runInNewContext(script,page,{filename:"app-history-coverage-fixture.js",timeout:5000});
  await vm.runInNewContext("refreshReceptionHistory()",page);
  const historyStatus = fixture.elements.get("history-status");
  const historyIntro = fixture.elements.get("history-intro-description");
  assert.equal(historyStatus.textContent, "受付履歴はまだありません。");
  assert.match(historyIntro.textContent, /会話が終わり保存されると/);
  assert.equal(list.children.length, 0);
  legacyRecords = [{id:"old-fictional",observedAt:"fixture-time",summary:"架空の以前の記録"}];
  vm.runInNewContext("updateReceptionHistory()",page);
  assert.equal(historyStatus.textContent, "現在の受付履歴は0件です。 以前の記録（このブラウザのみ）: 1件。");
  assert.match(historyIntro.textContent, /用件を選んで/);
  assert.equal(list.children.length, 1);
  historyResponse = {records:[record],last_write_status:"saved"};
  legacyRecords.push({id:"fixture-history",observedAt:"fixture-time",summary:"重複"});
  await vm.runInNewContext("refreshReceptionHistory()",page);
  assert.equal(historyStatus.textContent, "受付履歴: 1件。 以前の記録（このブラウザのみ）: 1件。");
  assert.doesNotMatch(historyStatus.textContent, /サーバー|重複/);
  assert.equal(list.children.length, 2);
  historyReadFails = true;
  await vm.runInNewContext("refreshReceptionHistory()",page);
  assert.match(historyStatus.textContent, /読み込めません.*前回.*再読み込み/);
  assert.equal(historyStatus.dataset.stale, "true");
  assert.equal(fixture.elements.get("history-refresh").textContent, "再読み込み");
  assert.doesNotMatch(historyStatus.textContent, /まだありません/);
  assert.equal(list.children.length, 2);
  assert.equal(list.children[0].children[0].children.find(el => el.tagName === "LABEL").children[0].disabled, true);
  historyReadFails = false;
  await vm.runInNewContext("refreshReceptionHistory()",page);
  assert.match(fixture.elements.get("history-action-status").textContent, /最新の保存内容を読み込みました/);
  assert.equal(historyStatus.dataset.stale, "false");
  assert.equal(fixture.elements.get("history-refresh").textContent, "更新");
  assert.equal(list.children[0].children[0].children.find(el => el.tagName === "LABEL").children[0].disabled, false);
  historyResponse = {records:[],last_write_status:"saved"};
  legacyRecords = [];
  await vm.runInNewContext("refreshReceptionHistory()",page);
  historyReadFails = true;
  await vm.runInNewContext("refreshReceptionHistory()",page);
  assert.match(historyStatus.textContent, /読み込めません.*前回読み込んだ受付履歴は表示されていません/);
  assert.doesNotMatch(historyIntro.textContent, /会話が終わり保存されると/);
  historyReadFails = false;
  historyResponse = {records:[record],last_write_status:"saved"};
  await vm.runInNewContext("refreshReceptionHistory()",page);
  storageFails = true;
  vm.runInNewContext("updateReceptionHistory()",page);
  assert.match(historyStatus.textContent, /受付履歴: 1件.*ブラウザ内の記録は読み取れないか/);
  assert.doesNotMatch(historyIntro.textContent, /会話が終わり保存されると/);
  assert.equal(list.children.length, 1);
  storageFails = false; legacyRecords = [];
  historyResponse = {records:[],last_write_status:"failed"};
  await vm.runInNewContext("refreshReceptionHistory()",page);
  assert.match(historyStatus.textContent, /まだありません.*直近の保存は失敗/);
  legacyRecords = [{id:"old-fictional",observedAt:"fixture-time",summary:"架空の以前の記録"}];
  vm.runInNewContext("updateReceptionHistory()",page);
  assert.match(historyStatus.textContent, /現在の受付履歴は0件.*直近の保存は失敗.*以前の記録/);
  assert.equal(list.children.length, 1);
  legacyRecords = [];
  historyResponse = {records:[record],last_write_status:"saved"};
  await vm.runInNewContext("refreshReceptionHistory()",page);
  const entry = list.children[0].children[0];
  const show = entry.children.find(el => el.textContent === "会話文字を開く");
  const transcript = entry.children.find(el => el.className === "history-transcript-container");
  const openTranscript = async () => { if (!transcript.hidden) await show.listeners.click(); await show.listeners.click(); };
  const guidance = entry.children.find(el => el.className === "history-reception-guidance");
  assert.match(guidance.textContent, /未取得または確認待ち.*会話文字.*受付内容を訂正できません/);
  await openTranscript();
  let note = transcript.children[0].textContent;
  assert.match(vm.runInNewContext("receptionProcessingText(undefined)", page), /処理理由は記録されていないか、この画面では未確認/);
  data.reception_observation = processingObservation;
  page.fixtureObservation = data.reception_observation;
  await openTranscript();
  note = transcript.children[0].textContent;
  assert.doesNotMatch(note, /保留 2件|拒否 1件|受付候補の処理理由/);
  assert.match(vm.runInNewContext("receptionProcessingText(fixtureObservation)", page), /保留 2件、拒否 1件、適用 0件.*現在の各項目の状態や保存成功とは別/);
  assert.match(vm.runInNewContext("receptionProcessingText(fixtureObservation)", page), /発信者の根拠文字を照合できず待機 2件.*根拠が複数に一致/);
  delete data.reception_observation.pending_reasons;
  await openTranscript();
  assert.match(vm.runInNewContext("receptionProcessingText(fixtureObservation)", page), /保留の理由は記録されていないか未確認/);
  assert.doesNotMatch(note, /fixture-do-not-display/);
  delete data.reception_observation;
  assert.match(note, /AI区間で受信した会話文字は保存済み.*通話全体の会話文字は不完全.*有人区間の会話文字は未取得/);
  assert.match(note, /切替要求の観測 2026\/11\/16 08:48:59（日本時間・JST）/);
  assert.match(note, /終話処理の観測 2026\/11\/16 09:05:01（日本時間・JST）/);
  assert.match(note, /実際の発声や受聴を証明しません/);
  data.status = "incomplete";
  data.coverage = {completeness:"unknown",human_gap:{...coverageGap,route:"unconfirmed",started_at:"not-a-time",ended_at:"2026-02-30T00:00:00+00:00"}};
  await openTranscript();
  note = transcript.children[0].textContent;
  assert.match(note, /保存未完了.*完全かは未確認.*切替の成立は未確認/);
  assert.match(note, /切替要求の観測 確認できません \/ 終話処理の観測 確認できません/);
  assert.doesNotMatch(note, /保存済み|not-a-time|2026-02-30/);
  data.coverage = undefined;
  await openTranscript();
  assert.match(transcript.children[0].textContent, /完全かは未確認.*有人交代した場合/);
  record.fields.name = {state:"confirmed",value:"架空"};
  record.candidate_provenance = {purpose:{origin:"ai",quote_alignment:"unverified",revision:1,
    connection_generation:1,ai_segment_id:"fixture-segment"}};
  vm.runInNewContext("serverReceptionRecords = [fixtureRecord]; renderReceptionHistory([])",page);
  const candidateEntry = list.children[0].children[0];
  assert.equal(candidateEntry.children[1].textContent, "通話の終了を記録");
  const columns = candidateEntry.children[0].children;
  assert.deepEqual(columns.map(column => column.children[0].textContent), ["日時", "氏名", "用件", "対応状況"]);
  assert.equal(columns[2].children[1].textContent, "架空");
  assert.match(columns[2].children[2].textContent, /AI候補・未確認/);
  assert.doesNotMatch(columns[2].children[2].textContent, /一致は未確認/);
  const candidateProvenance = candidateEntry.children.at(-1).children[1].textContent;
  assert.match(candidateProvenance, /会話文字との一致は未確認/);
  assert.match(candidateProvenance, /折り返し先: 辞退/);
  assert.doesNotMatch(candidateProvenance, /refused/);
  assert.match(columns[1].children[2].textContent, /確認根拠の保存なし/);
  assert.equal(candidateEntry.children.filter(el => el.tagName === "DETAILS").length, 1,
    "missing evidence must not create an empty disclosure; confirmation state remains available");
  record.confirmations = {name:{output_state:"llm-semantic",question_spans:[],answer:"架空の返答"}};
  vm.runInNewContext("historyRenderKey=''; renderReceptionHistory([])", page);
  assert.doesNotMatch(list.children[0].children[0].children.at(-1).children[1].textContent, /確認対象|undefined/);
  assert.equal(transcript.hidden, false);
  await show.listeners.click();
  assert.equal(transcript.hidden, true);
  assert.match(show.textContent, /開く/);
  assert.doesNotMatch(candidateEntry.children[2].textContent, /fixture-history|通話ID|Rust|試験connector/);
  assert.equal(candidateEntry.children[2].textContent, "折り返し先: 辞退");
  assert.equal(vm.runInNewContext(`receptionFieldLabel("確認済み: 架空", {origin:"ai",quote_alignment:"matched"})`, page),
    "相手が確認済み（AI候補・会話文字と一致）: 架空");
  assert.equal(vm.runInNewContext(`receptionFieldLabel("確認待ち: 架空", {origin:"ai",quote_alignment:"matched"})`, page),
    "AI候補・相手未確認（会話文字と一致）: 架空");
  assert.match(candidateEntry.children.find(el => el.className === "history-reception-guidance").textContent,
    /AI候補は相手に確認されていません.*会話文字.*受付内容を訂正できません/);
  record.fields.name = {state:"confirmed",value:"架空の桜",revision:7};
  record.confirmations.name = {revision:7,output_state:"llm-semantic",question_spans:[],question:"直前に整理した氏名",answer:"はい"};
  vm.runInNewContext("historyRenderKey=''; renderReceptionHistory([])", page);
  const evidenceText = () => list.children[0].children[0].children.at(-1).children[1].textContent;
  assert.match(evidenceText(), /確認対象の値: 架空の桜/);
  assert.match(evidenceText(), /AIの確認内容（AIの解釈）/);
  record.confirmations.name.revision = 8;
  vm.runInNewContext("historyRenderKey=''; renderReceptionHistory([])", page);
  assert.doesNotMatch(evidenceText(), /確認対象の値|架空の桜/);
  delete record.confirmations.name.revision;
  vm.runInNewContext("historyRenderKey=''; renderReceptionHistory([])", page);
  assert.doesNotMatch(evidenceText(), /確認対象の値|架空の桜/);
  record.fields.name.revision = 7; record.confirmations.name.revision = 7; record.fields.name.state = "pending";
  vm.runInNewContext("historyRenderKey=''; renderReceptionHistory([])", page);
  assert.doesNotMatch(evidenceText(), /確認対象の値|架空の桜/);
  // The history keeps where the caller's audio went for that call.
  record.phone_audio = {version:1,worker:null,wsl:{received:3882,sent:2298,stale:1581,future:0,early:0,repeat:3,
    age_max_ms:420,aged_100ms:2000,loop_gap_max_ms:300}};
  vm.runInNewContext("historyRenderKey=''; renderReceptionHistory([])", page);
  const audioEntry = list.children[0].children[0].children.find(el => el.className === "history-phone-audio");
  assert(audioEntry, "history phone audio details");
  assert.equal(audioEntry.children[0].textContent, "相手の声の受け取り（PC内の記録）");
  assert.match(audioEntry.children[1].textContent, /抜けた割合の目安：WSL→受付 41%/);
  assert.match(audioEntry.children[1].textContent, /WSLで受信：3882・受付へ転送 2298・遅れて破棄 1581/);
  assert.doesNotMatch(audioEntry.children[1].textContent, /AIの声：/);  // No worker counts: nothing to say.
  // The 12/07 13:47 call (v0.2.13): the reception sent 1634 AI frames, the worker played 54.
  record.phone_audio = {version:2,
    worker:{stream_ms:33040,samples:487680,reads:1016,read_gap_max_ms:56,read_late:0,frames_sent:1524,frames_refused:0,
      frame_age_max_ms:56,output_played:54,output_expired:828},
    wsl:{received:1524,sent:1520,stale:0,future:0,early:0,repeat:4,age_max_ms:73,aged_100ms:0,loop_gap_max_ms:6},
    output:{received:1634,sent:1634,stale:0,dropped:0}};
  vm.runInNewContext("historyRenderKey=''; renderReceptionHistory([])", page);
  const aiEntry = list.children[0].children[0].children.find(el => el.className === "history-phone-audio");
  assert.match(aiEntry.children[1].textContent,
    /AIの声：再生 1\.1秒／破棄 16\.6秒（相手に届いた割合 6%）\n※AIの声の多くが相手に届いていない可能性があります。/);
  assert.match(aiEntry.children[1].textContent,
    /AIの声の数え合わせ：受付から 1634 ＝ 再生 54・遅れて破棄 828・WSLで破棄 0・通話の音声が止まった後に届いた分 752\n/);
  assert.match(aiEntry.children[1].textContent, /AIの声（受付→WSL）：受付から 1634・通話workerへ送信 1634/);
  assert.match(aiEntry.children[1].textContent, /AIの声（通話worker）：再生 54・遅れて破棄 828\n/);
  // The 12/07 14:15 call (v0.2.14): seconds and share from the same frame counts.
  record.phone_audio = {...record.phone_audio,
    worker: {...record.phone_audio.worker, output_played: 1205, output_expired: 196},
    output: {received: 1574, sent: 1574, stale: 0, dropped: 0}};
  vm.runInNewContext("historyRenderKey=''; renderReceptionHistory([])", page);
  let shownAi = list.children[0].children[0].children.find(el => el.className === "history-phone-audio").children[1].textContent;
  assert.match(shownAi, /AIの声：再生 24\.1秒／破棄 3\.9秒（相手に届いた割合 86%）\n※AIの声の一部が相手に届いていない可能性があります。/);
  assert.match(shownAi, /受付から 1574 ＝ 再生 1205・遅れて破棄 196・WSLで破棄 0・通話の音声が止まった後に届いた分 173\n/);
  // Worker 0.0.6.0 counts the quiet frames it skipped and the frames left unread.
  record.phone_audio = {...record.phone_audio,
    worker: {...record.phone_audio.worker, output_played: 1380, output_expired: 10, output_trimmed: 9, output_left: 173,
      output_age_max_ms: 190}};
  vm.runInNewContext("historyRenderKey=''; renderReceptionHistory([])", page);
  shownAi = list.children[0].children[0].children.find(el => el.className === "history-phone-audio").children[1].textContent;
  assert.match(shownAi, /AIの声：再生 27\.6秒／破棄 0\.2秒（相手に届いた割合 99%）\nAIの声の数え合わせ/);
  assert.match(shownAi, /受付から 1574 ＝ 再生 1380・遅れて破棄 10・遅れを縮めるため詰めた無音 9・WSLで破棄 0・通話の音声が止まった後に届いた分 173・その他 2\n/);
  assert.match(shownAi, /AIの声（通話worker）：再生 1380・遅れて破棄 10・詰めた無音 9・再生した声の最大の遅れ 190ms/);
  delete record.phone_audio;
  console.log("PASS: coverage, history failure recovery and same-field confirmed-revision evidence.");
})();

// The real document and app.js in an isolated browser. All application
// transports, the clock and the microphone are synthetic; no real service,
// saved key, history, microphone or paid connector is available to this page.
async function beginnerBrowserRegression(outputRoot) {
  const http = require("node:http");
  const crypto = require("node:crypto");
  const {spawn} = require("node:child_process");
  const {setTimeout: delay} = require("node:timers/promises");
  const edge = process.env.DENWAMATE_EDGE || "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe";
  assert(fs.existsSync(edge), "installed Edge is required for the isolated browser regression");
  assert(outputRoot, "capture directory is required");
  const run = path.join(outputRoot, `fixture-${Date.now()}-${process.pid}`);
  fs.mkdirSync(run, {recursive: true});
  const profile = path.join(run, "edge-profile");

  const bootstrap = `
"use strict";
Date.now = () => window.fixture.now;
const makeStatus = () => ({type:"status",state:"idle",entrypoint:"mock",incoming_mode:"mock",human:{ready:false,mode:"synthetic",to_browser:0,from_browser:0,played_frames:0},
  fields:{name:"未取得",purpose:"未取得",callback:"未取得"},handoff:"未要求",ai:"fixture",events:[],binding:null,summary:null,asterisk:false,rust:false,ai_packets:0});
window.fixture = {now:Date.parse("2026-11-16T14:59:59Z"), phase:"idle", status:makeStatus(), actions:[], microphoneRequests:0, tracksStopped:0,
  holdPrepare:false, queuedCancel:false, failPrepare:false, throwPrepare:false, holdMic:false,
  keyState:"saved",
  budget:{mode:"external-self-confirmation",allowed:true,reason:"external_confirmation"},
  reply(action, ok, extra={}) { if (Object.hasOwn(extra,"budget")) this.budget=extra.budget;
    if (Object.hasOwn(extra,"key_state")) this.keyState=extra.key_state;
    this.setup.onmessage({data:JSON.stringify({type:"setup",action,ok,phase:this.phase,key_state:this.keyState,
      test_backend:false,budget:this.budget,...extra})}); },
  prepareReply() {
    if (this.failPrepare) { this.failPrepare=false; this.phase="idle"; this.reply("prepare",false); }
    else {
      const mode=this.actions.filter(x=>x.message.action==="prepare").at(-1)?.message.settings.budget_mode;
      const budget=mode==="browser-user-operation" ?
        {mode,allowed:true,reason:"user_confirmation",monetary_cap_guaranteed:false} :
        {mode:"external-self-confirmation",allowed:true,reason:"external_confirmation"};
      this.phase="prepared"; this.reply("prepare",true,{preparation_nonce:"fixture-nonce",budget});
    }
  },
  cancelReply() { this.phase="idle"; this.status=makeStatus(); this.reply("cancel",true); this.emit(); },
  flush() { this.prepareReply(); if (this.queuedCancel) { this.queuedCancel=false; this.cancelReply(); } },
  emit(patch={}) { this.status={...this.status,...patch}; this.control.onmessage({data:JSON.stringify(this.status)}); },
  setupPhase(phase) { this.phase=phase; this.reply("status",true); },
  ready(phase, budget) { this.phase=phase; this.budget=budget; this.setup.onmessage({data:JSON.stringify({type:"ready",token:"fixture-token",
    phase,key_state:"saved",test_backend:false,budget})}); },
  reset() { this.phase="idle"; this.status=makeStatus(); this.reply("reset",true); this.emit(); }
};
class FixtureSocket {
  static OPEN=1;
  constructor(url) { this.url=url; this.readyState=0; this.bufferedAmount=0;
    setTimeout(() => { this.readyState=1; this.onopen?.();
      if (url.endsWith("/setup")) { fixture.setup=this; this.onmessage({data:JSON.stringify({type:"ready",token:"fixture-token",phase:"idle",key_state:"saved",test_backend:false,budget:{mode:"external-self-confirmation",allowed:true,reason:"external_confirmation"}})}); }
      if (url.endsWith("/control")) { if (!fixture.control) { fixture.control=this; fixture.emit(); } }
      if (url.endsWith("/external-caller")) fixture.external=this;
    },0);
  }
  send(data) {
    if (typeof data !== "string") return;
    const m=JSON.parse(data); fixture.actions.push({url:this.url,message:m});
    if (this.url.endsWith("/setup")) {
      if (m.action==="prepare" && fixture.throwPrepare) { fixture.throwPrepare=false; throw new Error("fixture send failure"); }
      if (m.action==="prepare") { if (!fixture.holdPrepare) fixture.prepareReply(); }
      else if (m.action==="start") { fixture.phase="starting"; fixture.reply("start",true); }
      else if (m.action==="cancel") { if (fixture.holdPrepare) fixture.queuedCancel=true; else fixture.cancelReply(); }
      else if (m.action==="reset") fixture.reset();
      else if (m.action==="status") fixture.reply("status",true);
    } else if (this.url.endsWith("/control") && m.action==="hangup") {
      this.onmessage({data:JSON.stringify({type:"result",ok:true})});
      fixture.emit({state:"ending",history_save:"saving",transcript_save:"open"});
    } else if (this.url.endsWith("/external-caller") && m.type==="external-pcm") {
      this.onmessage({data:JSON.stringify({type:"ready",rate:8000,frame_samples:160,server_monotonic:0})});
    }
  }
  close() { this.readyState=3; this.onclose?.(); }
}
window.WebSocket=FixtureSocket;
window.fetch=async (url) => ({ok:true,json:async()=>String(url).startsWith("/reception-history") ? {records:[],last_write_status:"none"} : fixture.status});
class FakeAudioContext {
  constructor() { this.state="running"; this.currentTime=0; this.destination={}; this.audioWorklet={addModule:async()=>{}}; }
  async resume() {} async close() { this.state="closed"; }
  createMediaStreamSource() { return {connect(){},disconnect(){}}; }
}
window.AudioContext=FakeAudioContext;
window.AudioWorkletNode=class { constructor(){this.port={postMessage(){},onmessage:null};} connect(){} disconnect(){} };
Object.defineProperty(navigator,"mediaDevices",{configurable:true,value:{getUserMedia:async()=>{
  fixture.microphoneRequests++; const track={readyState:"live",stop(){this.readyState="ended";fixture.tracksStopped++;},addEventListener(){}};
  const stream={getTracks:()=>[track],getAudioTracks:()=>[track]};
  if (fixture.holdMic) return new Promise(resolve=>{fixture.resolveMic=()=>resolve(stream);});
  return stream;
}}});
`;
  const fixtureHtml = html.replace('<script src="/app.js" defer></script>',
    '<script src="/fixture.js"></script><script src="/app.js" defer></script>');
  const server = http.createServer((req, res) => {
    const files = {"/": ["text/html; charset=utf-8", fixtureHtml], "/fixture.js": ["text/javascript", bootstrap],
      "/app.js": ["text/javascript; charset=utf-8", script],
      "/style.css": ["text/css; charset=utf-8", fs.readFileSync(path.join(root, "web", "style.css"), "utf8")]};
    const item = files[req.url];
    if (!item) { res.writeHead(404); res.end(); return; }
    res.writeHead(200, {"Content-Type": item[0], "Cache-Control": "no-store"}); res.end(item[1]);
  });
  await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
  const port = server.address().port;
  // Without these, Edge signs the new profile in with the Windows account and
  // syncs that person's data into it.
  const proc = spawn(edge, ["--headless=new", "--disable-gpu", "--disable-background-networking",
    "--no-first-run", "--no-default-browser-check", "--disable-sync",
    "--disable-features=msImplicitSignin,msEdgeSignInWithWindowsAccount,EdgeSync",
    "--remote-debugging-port=0", `--user-data-dir=${profile}`, "about:blank"],
    {stdio: ["ignore", "ignore", "pipe"], windowsHide: true});
  let browserError = "";
  proc.stderr.on("data", chunk => { browserError = (browserError + chunk.toString()).slice(-4000); });
  let ws, completed = false;
  try {
    const activePort = path.join(profile, "DevToolsActivePort");
    let debugPort;
    for (let i = 0; i < 100; i++) {
      if (proc.exitCode !== null) throw new Error("isolated Edge exited: " + proc.exitCode + " " + browserError);
      if (fs.existsSync(activePort)) { debugPort = Number(fs.readFileSync(activePort, "utf8").split(/\r?\n/)[0]); break; }
      await delay(100);
    }
    assert(debugPort, "isolated Edge debugging port unavailable");
    const targets = await (await fetch(`http://127.0.0.1:${debugPort}/json/list`)).json();
    const target = targets.find(item => item.type === "page");
    assert(target?.webSocketDebuggerUrl, "isolated Edge page unavailable");
    ws = new WebSocket(target.webSocketDebuggerUrl);
    await new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = reject; });
    let serial = 0;
    const pendingCalls = new Map();
    ws.onmessage = ({data}) => {
      const message = JSON.parse(data);
      if (!message.id || !pendingCalls.has(message.id)) return;
      const {resolve, reject} = pendingCalls.get(message.id); pendingCalls.delete(message.id);
      if (message.error) reject(new Error(message.error.message)); else resolve(message.result);
    };
    const cdp = (method, params = {}) => new Promise((resolve, reject) => {
      const id = ++serial; pendingCalls.set(id, {resolve, reject}); ws.send(JSON.stringify({id, method, params}));
    });
    const evaluate = async expression => {
      const result = await cdp("Runtime.evaluate", {expression, returnByValue: true, awaitPromise: true});
      if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
      return result.result.value;
    };
    const waitFor = async (expression, label) => {
      for (let i = 0; i < 100; i++) { if (await evaluate(expression)) return; await delay(50); }
      throw new Error(label);
    };
    const click = async selector => {
      if (selector === "#beginner-start" &&
          !await evaluate("document.querySelector('#beginner-start').getClientRects().length")) {
        await evaluate("document.querySelector('#nav-settings').click();true");
        return evaluate("document.querySelector('#settings-pc-start').click();true");
      }
      return evaluate(`document.querySelector(${JSON.stringify(selector)}).click();true`);
    };
    const checked = selector => evaluate(`document.querySelector(${JSON.stringify(selector)}).checked`);
    const text = selector => evaluate(`document.querySelector(${JSON.stringify(selector)}).innerText`);
    const assertHeaderState = async label => {
      const state = await text("#journey-state"), header = await text("#mode-tag");
      assert(header.startsWith(state), `${label}: header "${header}" does not reflect "${state}"`);
    };

    const captureNames = [];
    const capture = async (name, width = 1360, selector = null) => {
      await cdp("Emulation.setDeviceMetricsOverride", {width, height:1000, deviceScaleFactor:1, mobile:false});
      await evaluate("scrollTo(0,0);true");
      const height = await evaluate("Math.ceil(Math.max(document.documentElement.scrollHeight, document.body.scrollHeight))");
      const image = await cdp("Page.captureScreenshot", {format:"png", captureBeyondViewport:true,
        clip:{x:0,y:0,width,height,scale:1}});
      fs.writeFileSync(path.join(run, name), Buffer.from(image.data, "base64"), {flag:"wx"});
      captureNames.push(name);
    };
    await cdp("Page.enable");
    await cdp("Runtime.enable");
    // A separate synthetic page holds the prepare reply so the explicit
    // settings entry and consents can be checked before any start action.
    await cdp("Page.navigate", {url: `http://127.0.0.1:${port}/`});
    await waitFor("!!window.fixture?.control && !document.querySelector('#beginner-start').disabled", "consent fixture unavailable");
    await evaluate(`fixture.isolatedConsentCase=true;fixture.now=Date.parse("2026-11-16T14:00:00Z");
      fixture.holdPrepare=true;renderJourney();true`);
    await click("#nav-settings");
    assert.equal(await evaluate("document.querySelector('#settings-pc-start').getClientRects().length > 0"), true);
    assert.equal(await evaluate("document.querySelector('#settings-pc-start').disabled"), false);
    assert.equal(await evaluate("document.querySelector('#api-mode').value"), "mock");
    assert.equal(await evaluate("fixture.actions.filter(x=>x.message.action==='prepare').length"), 0);
    assert.equal(await evaluate("fixture.actions.filter(x=>x.message.action==='start').length"), 0);
    assert.equal(await evaluate("fixture.microphoneRequests"), 0);
    await click("#settings-pc-start");
    for (const selector of ["#beginner-terms", "#beginner-cost", "#beginner-confirm-start"])
      assert.equal(await evaluate("document.querySelector(" + JSON.stringify(selector) + ").getClientRects().length > 0"), true, selector);
    assert.equal(await checked("#beginner-terms"), false);
    assert.equal(await checked("#beginner-cost"), false);
    assert.equal(await evaluate("document.querySelector('#beginner-confirm-start').disabled"), true);
    await click("#beginner-terms");
    assert.equal(await checked("#beginner-terms"), true);
    assert.equal(await checked("#beginner-cost"), false);
    assert.equal(await evaluate("document.querySelector('#beginner-confirm-start').disabled"), true);
    assert.equal(await evaluate("fixture.actions.filter(x=>x.message.action==='prepare').length"), 0);
    await click("#beginner-cost");
    assert.equal(await checked("#beginner-cost"), true);
    assert.equal(await evaluate("document.querySelector('#beginner-confirm-start').disabled"), false);
    assert.equal(await evaluate("document.querySelector('#api-mode').value"), "mock");
    assert.equal(await evaluate("fixture.actions.filter(x=>x.message.action==='prepare').length"), 0);
    assert.equal(await evaluate("fixture.actions.filter(x=>x.message.action==='start').length"), 0);
    assert.equal(await evaluate("fixture.microphoneRequests"), 0);
    await click("#beginner-confirm-start");
    assert.equal(await evaluate("document.querySelector('#api-mode').value"), "live");
    assert.equal(await evaluate("fixture.actions.filter(x=>x.message.action==='prepare').length"), 1);
    assert.equal(await evaluate("fixture.actions.filter(x=>x.message.action==='start').length"), 0);
    assert.equal(await evaluate("fixture.microphoneRequests"), 0);
    const consentSettings = await evaluate("fixture.actions.find(x=>x.message.action==='prepare').message.settings");
    assert.deepEqual([consentSettings.spec_reviewed, consentSettings.live_consent, consentSettings.backend_consent,
      consentSettings.external_audio_consent, consentSettings.external_cost_confirmed], [true, true, true, true, true]);

    // Start the original regression with a fresh synthetic document and fixture.
    await cdp("Page.navigate", {url: `http://127.0.0.1:${port}/`});
    await waitFor("!!window.fixture?.control && !window.fixture.isolatedConsentCase && !document.querySelector('#beginner-start').disabled", "initial screen unavailable");
    await assertHeaderState("connected idle");
    assert.equal(await text("#journey-state"), "会話は未開始です", "expired idle state must not imply disconnection");
    assert.match(await text("#journey-next"), /期限.*開始できません/);
    assert.match(await evaluate("document.querySelector('#beginner-expiry').textContent"), /期限.*切れ/);
    assert.match(await evaluate("document.querySelector('#beginner-expiry').textContent"), /2026年11月16日23時59分59秒.*日本時間/);
    assert.equal(await evaluate("document.querySelector('#beginner-start').getClientRects().length"), 0);
    assert.equal(await evaluate("document.querySelector('#beginner-key').getClientRects().length"), 0);
    assert.equal(await evaluate("document.body.dataset.view"), "reception");
    assert.equal(await evaluate("document.querySelector('#nav-reception').getAttribute('aria-current')"), "page");
    assert.equal(await evaluate("document.querySelector('#api-panel').getClientRects().length"), 0);
    await capture("expired-desktop.png");
    // A rejected/unknown PREPARE does not gate the old AI; a later failed
    // handoff does. Both the reception and shared banner must say what to do.
    for (const entrypoint of ["mock", "incoming"]) {
      await evaluate(`fixture.setupPhase(${JSON.stringify(entrypoint === "incoming" ? "running" : "idle")});
        fixture.emit({entrypoint:${JSON.stringify(entrypoint)},incoming_mode:"live",connector_kind:"injected-test",
          state:"mock-ai",handoff:"準備未確認・交代は実行していません",
          binding:${entrypoint === "incoming" ? JSON.stringify({call_record_id:"fixture-handoff",connection_generation:1,owner:"ai"}) : "null"},
          target_attached:${entrypoint === "incoming"},asterisk:true,rust:true,
          external_caller:{available:false,ready:true,counts:{}}});true`);
      for (const width of [320, 390]) {
        await cdp("Emulation.setDeviceMetricsOverride", {width, height:1000, deviceScaleFactor:1, mobile:false});
        assert.match(await text("#journey-state"), /交代準備.*未確認/);
        const recovery = await text("#journey-next");
        assert.match(recovery, /交代は実行しておらず.*AIは停止していません/);
        assert.match(recovery, entrypoint === "incoming" ?
          /「自分で対応」を再度選ぶか「会話を終える」/ :
          /「人相当へ模擬交代」を再度選ぶか「終話」/);
        assert.equal(await text("#activity-detail"), await text("#journey-next"));
        assert.equal(await evaluate("document.querySelector('#handoff').disabled"), false);
        assert.equal(await evaluate("document.querySelector('#call-panel').getClientRects().length > 0"), true);
        assert.equal(await evaluate("document.documentElement.scrollWidth<=innerWidth"), true, "PREPARE notice overflows");
        await assertHeaderState("PREPARE unconfirmed");
        if (entrypoint === "incoming") await capture(`handoff-prepare-unconfirmed-${width}.png`, width);
      }
      await evaluate(`fixture.emit({handoff:"準備失敗・元応対を維持"});true`);
      assert.match(await text("#journey-next"), /元のAI応対を維持/);
      for (const reason of ["受付凍結未確認・AI停止を維持", "切替後の媒体未確認・AI停止を維持"]) {
        await evaluate(`fixture.emit({state:"handoff-failed",handoff:${JSON.stringify(reason)}});true`);
        for (const width of [320, 390]) {
          await cdp("Emulation.setDeviceMetricsOverride", {width, height:1000, deviceScaleFactor:1, mobile:false});
          assert.match(await text("#journey-state"), /交代未成立・AI停止中/);
          const notice = await text("#journey-next");
          assert.match(notice, entrypoint === "incoming" ?
            /自動復帰しません.*会話を終える.*終了を要求.*通常の終話ができない時.*安全停止を要求.*終了は別に確認/ :
            /自動復帰しません.*終話.*試験停止/);
          if (entrypoint === "incoming") assert.doesNotMatch(notice, /試験停止/);
          assert.equal(await text("#activity-state"), await text("#journey-state"));
          assert.equal(await text("#activity-detail"), await text("#journey-next"));
          assert.equal(await evaluate("document.querySelector('#hangup').disabled"), false);
          assert.equal(await evaluate("document.querySelector('#stop').disabled"), false);
          assert.equal(await evaluate("document.querySelector('#beginner-stop').getClientRects().length > 0"), true);
          assert.equal(await evaluate("document.documentElement.scrollWidth<=innerWidth"), true, "failed handoff notice overflows");
          await assertHeaderState("failed handoff");
          if (entrypoint === "incoming" && reason.startsWith("受付凍結"))
            await capture(`handoff-failed-${width}.png`, width);
        }
      }
      for (const target of ["settings", "history"]) {
        await click("#nav-" + target);
        assert.match(await text("#activity-state"), /交代未成立・AI停止中/);
        const notice = await text("#activity-detail");
        assert.match(notice, entrypoint === "incoming" ?
          /自動復帰しません.*会話を終える.*終了を要求.*通常の終話ができない時.*安全停止を要求.*終了は別に確認/ :
          /自動復帰しません.*終話.*試験停止/);
        if (entrypoint === "incoming") assert.doesNotMatch(notice, /試験停止/);
        assert.equal(await evaluate("document.querySelector('#beginner-stop').getClientRects().length > 0"), true);
      }
      await click("#activity-return");
    }
    await evaluate(`fixture.phase="idle";fixture.reply("status",true);fixture.status=makeStatus();fixture.emit();true`);
    await cdp("Emulation.setDeviceMetricsOverride", {width:1360, height:1000, deviceScaleFactor:1, mobile:false});
    // Reproduce the non-sensitive public /setup ready shape exactly: no nonce
    // belongs to this socket. Navigation is read-only; the mock remains blocked.
    await evaluate(`fixture.ready("prepared",{mode:"external-self-confirmation",allowed:false,reason:"already_used"});true`);
    assert.match(await text("#journey-state"), /別の画面で準備中/);
    assert.match(await text("#journey-next"), /単回枠は使用済み.*キーを再入力しても解除されません/);
    assert.match(await text("#journey-next"), /この画面からは開始や取消ができません/);
    assert.match(await text("#journey-next"), /受付履歴.*設定.*切り替えは準備の中止ではありません/);
    assert.match(await text("#journey-next"), /準備が解除され.*ボタンが有効なら.*非課金の模擬体験/);
    assert.match(await text("#activity-detail"), /会話はまだ始まっていません/);
    assert.doesNotMatch(await text("#activity-detail"), /試験は続きます/);
    assert.equal(await evaluate("document.querySelector('#beginner-stop').hidden"), true);
    assert.equal(await evaluate("document.querySelector('#api-cancel').disabled"), true);
    assert.equal(await evaluate("document.querySelector('#api-start').disabled"), true);
    assert.equal(await evaluate("document.querySelector('#start').disabled"), true);
    const usedBeforeNav = await evaluate("fixture.actions.filter(x=>x.message.action!=='status').length");
    await capture("used-other-ready-desktop.png");
    for (const width of [320, 390]) {
      await capture(`used-other-ready-${width}.png`, width);
      assert.equal(await evaluate("document.documentElement.scrollWidth<=innerWidth"), true, "used-slot guidance overflows");
    }
    for (const view of ["history", "settings"]) {
      await click("#nav-" + view);
      assert.equal(await evaluate("document.body.dataset.view"), view);
      assert.doesNotMatch(await text("#activity-detail"), /試験は続きます/);
    }
    await click("#activity-return");
    assert.equal(await evaluate("document.body.dataset.view"), "reception");
    assert.equal(await evaluate("fixture.actions.filter(x=>x.message.action!=='status').length"), usedBeforeNav);
    // Preserve the currently active mock, not only its stop button, when
    // another socket owns the separate preparation. All transports are fakes.
    for (const [patch, statePattern, warningPattern] of [
      [{state:"handoff-failed",handoff:"受付凍結未確認・AI停止を維持"}, /交代未成立・AI停止中/, /AIへは自動復帰しません/],
      [{state:"mock-ai",handoff:"準備未確認・交代は実行していません"}, /交代準備.*未確認/, /交代は実行しておらず、AIは停止していません/],
      [{state:"human",human:{ready:false,mode:"synthetic",to_browser:0,from_browser:0,played_frames:0}}, /音声が切断/, /AIへは自動復帰しません/],
    ]) {
      await evaluate(`fixture.status=makeStatus();fixture.emit(${JSON.stringify(patch)});true`);
      assert.match(await text("#journey-state"), statePattern);
      assert.match(await text("#journey-next"), warningPattern);
      assert.match(await text("#journey-next"), /模擬体験を停止する/);
      assert.equal(await evaluate("document.querySelector('#call-panel').getClientRects().length > 0"), true);
      assert.equal(await evaluate("document.querySelector('#handoff').disabled && document.querySelector('#hangup').disabled"), true);
      assert.equal(await evaluate("document.querySelector('#api-cancel').disabled"), true);
      assert.equal(await evaluate("document.querySelector('#beginner-stop').getClientRects().length > 0"), true);
      await assertHeaderState("active mock overlaps preparation");
      for (const view of ["history", "settings"]) {
        await click("#nav-" + view);
        assert.match(await text("#activity-state"), statePattern);
        assert.equal(await text("#activity-detail"), await text("#journey-next"));
        assert.equal(await evaluate("document.querySelector('#beginner-stop').getClientRects().length > 0"), true);
      }
      await click("#activity-return");
      if (patch.state === "handoff-failed") {
        await capture("mock-overlap-handoff-failed-390.png", 390);
        assert.equal(await evaluate("document.documentElement.scrollWidth<=innerWidth"), true);
      }
      const beforeMockStop = await evaluate("fixture.actions.filter(x=>x.message.action==='cancel').length");
      const previousStops = await evaluate("fixture.actions.filter(x=>x.message.action==='stop').length");
      await click("#beginner-stop");
      await waitFor(`fixture.actions.filter(x=>x.message.action==='stop').length>${previousStops}`, "active mock stop not sent");
      assert.equal(await evaluate("fixture.actions.filter(x=>x.message.action==='stop').at(-1).url.endsWith('/control')"), true);
      assert.equal(await evaluate("fixture.actions.filter(x=>x.message.action==='cancel').length"), beforeMockStop);
    }
    await evaluate("fixture.status=makeStatus();fixture.emit();true");
    // The same refusal on this socket's preparation must show the reason,
    // not the nonce fallback, and only its own cancel control is available.
    await evaluate(`fixture.now=Date.parse("2026-11-16T14:00:00Z");
      fixture.reply("prepare",true,{budget:{mode:"external-self-confirmation",allowed:false,reason:"already_used"}});true`);
    assert.match(await text("#journey-state"), /開始できません/);
    assert.match(await text("#journey-next"), /単回枠は使用済み.*キーを再入力しても解除されません/);
    assert.match(await text("#journey-next"), /接続を中止する.*中止しても使用済みの単回枠は戻りません/);
    assert.doesNotMatch(await text("#activity-detail"), /試験は続きます/);
    assert.equal(await evaluate("document.querySelector('#api-start').disabled"), true);
    assert.equal(await evaluate("document.querySelector('#beginner-stop').getClientRects().length > 0"), true);
    await capture("used-owned-prepared-desktop.png", 1360);
    await capture("used-owned-prepared-390.png", 390);
    assert.equal(await evaluate("document.documentElement.scrollWidth<=innerWidth"), true, "owned used-slot guidance overflows");
    const cancelsBeforeUsed = await evaluate("fixture.actions.filter(x=>x.message.action==='cancel').length");
    await click("#beginner-stop"); // The browser fixture only; no real cancel is sent.
    assert.equal(await evaluate("fixture.actions.filter(x=>x.message.action==='cancel').length"), cancelsBeforeUsed + 1);
    await evaluate(`fixture.reply("status",true,{budget:{mode:"external-self-confirmation",allowed:false,reason:"already_used"}});true`);
    assert.equal(await evaluate("document.querySelector('#start').disabled"), false);
    assert.match(await text("#journey-next"), /単回枠は使用済み.*キーを再入力しても解除されません/);
    await click("#beginner-start"); await click("#beginner-terms"); await click("#beginner-cost");
    assert.equal(await evaluate("document.querySelector('#beginner-confirm-start').disabled"), true);
    assert.match(await text("#beginner-confirm-reason"), /単回枠は使用済み/);
    await click("#beginner-confirm-start");
    assert.equal(await evaluate("fixture.actions.filter(x=>x.message.action==='prepare').length"), 0);
    await click("#beginner-back");
    assert.equal(await evaluate("fixture.actions.filter(x=>x.message.action==='start').length"), 0);
    await evaluate(`fixture.now=Date.parse("2026-11-16T14:59:59Z");renderJourney();true`);
    const beforeOpen = await evaluate("fixture.actions.filter(x=>x.message.action!=='status').length");
    // Another socket's prepared state is visible but cannot be cancelled or
    // started by this page. Merely viewing it sends no action.
    await evaluate(`fixture.phase="prepared";fixture.reply("status",true,{preparation_nonce:"fixture-other",
      budget:{mode:"external-self-confirmation",allowed:true,reason:"external_confirmation"}});true`);
    assert.match(await text("#journey-state"), /別の画面で準備中/);
    assert.equal(await evaluate("document.querySelector('#beginner-stop').hidden"), true);
    assert.equal(await evaluate("document.querySelector('#api-cancel').disabled"), true);
    assert.equal(await evaluate("document.querySelector('#api-start').disabled"), true);
    await evaluate(`fixture.reply("status",true,{test_backend:true});true`);
    assert.equal(await evaluate("document.querySelector('#api-start-test').disabled"), true);
    await click("#api-cancel");
    assert.equal(await evaluate("fixture.actions.filter(x=>x.message.action!=='status').length"), beforeOpen);
    await capture("other-owner-prepared-desktop.png");
    await evaluate(`fixture.phase="idle";fixture.reply("status",true,{budget:{mode:"external-self-confirmation",allowed:true,reason:"external_confirmation"}});
      document.querySelector('#api-mode').value="mock";
      document.querySelector('#api-mode').dispatchEvent(new Event("change"));true`);
    // The ordinary key area does not require selecting a live test mode.
    await click("#nav-settings");
    assert.equal(await evaluate("document.querySelector('#api-mode').value"), "mock");
    await evaluate(`document.querySelector('#api-key').value='synthetic-key-only';
      document.querySelector('#api-key').dispatchEvent(new Event('input'));true`);
    assert.equal(await evaluate("document.querySelector('#api-save-key').disabled"), false);
    await evaluate(`document.querySelector('#api-key').value='';
      document.querySelector('#api-key').dispatchEvent(new Event('input'));true`);
    await capture("key-setup-desktop.png", 1360, "#api-panel");
    await evaluate("document.querySelector('#nav-history').focus();true");
    assert.equal(await evaluate("document.activeElement.id"), "nav-history");
    await cdp("Input.dispatchKeyEvent", {type:"keyDown", key:"Enter", code:"Enter", text:"\r",
      unmodifiedText:"\r", windowsVirtualKeyCode:13, nativeVirtualKeyCode:13});
    await cdp("Input.dispatchKeyEvent", {type:"keyUp", key:"Enter", code:"Enter", windowsVirtualKeyCode:13});
    assert.equal(await evaluate("document.body.dataset.view"), "history");
    await capture("history-empty-desktop.png");
    assert.equal(await evaluate("document.activeElement.id"), "nav-history");
    await click("#nav-reception");
    // Missing keys are handled in settings without sending a key, starting a
    // call or acquiring a microphone.
    await evaluate(`fixture.reply("status",true,{key_state:"not_saved"});true`);
    await evaluate(`fixture.reply("status",true);true`);
    assert.equal(await evaluate("setupKeyState"), "not_saved", "fixture polling lost the simulated key state");
    assert.equal(await evaluate("document.querySelector('#beginner-key-settings').getClientRects().length"), 0);
    await click("#nav-settings");
    assert.equal(await evaluate("document.body.dataset.view"), "settings");
    assert.equal(await evaluate("document.querySelector('#api-panel').open"), true);
    assert.equal(await evaluate("document.querySelector('#customer-key-edit').open"), true);

    for (const selector of ["#goal-phone", "#goal-try", "#goal-reception", "#dots-try", "#technical-info", "#api-mode", "#api-fields"]) {
      assert.equal(await evaluate("document.querySelector(" + JSON.stringify(selector) + " ).getClientRects().length"), 0, selector);
    }
    assert.equal(await evaluate("document.querySelector('#api-panel details:has(> #customer-model-voice) > summary').getClientRects().length > 0"), true);
    assert.equal(await evaluate("document.querySelector('#customer-model-voice').parentElement.open"), false);
    await click("#api-panel details:has(> #customer-model-voice) > summary");
    assert.equal(await evaluate("document.querySelector('#customer-model-voice').parentElement.open"), true);
    assert.equal(await evaluate("document.querySelector('#customer-model-voice').getClientRects().length > 0"), true);
    assert.match(await text("#customer-model-voice"), /gpt-live-1.*harema.*gpt-6-luna.*1024/);
    assert.doesNotMatch(await text("#other-features"), /試験|診断|模擬|財務/);
    await capture("settings-desktop.png", 1360, "#settings-intro");
    await capture("settings-narrow.png", 390);
    await evaluate(`fixture.reply("status",true,{key_state:"saved"});true`);
    await click("#nav-reception");
    assert.equal(await evaluate("document.querySelector('#beginner-key').getClientRects().length"), 0);
    assert.equal(await evaluate("document.querySelector('#api-mode').value"), "mock");
    assert.equal(await evaluate("document.querySelector('#start').disabled"), false,
      "viewing detailed settings must not make the separate mock exercise unavailable");
    assert.equal(await evaluate("fixture.actions.filter(x=>x.message.action!=='status').length"), beforeOpen);
    assert.equal(await evaluate("fixture.microphoneRequests"), 0);
    await click("#beginner-start");
    assert.equal(await evaluate("document.querySelector('#start').getClientRects().length"), 0);
    assert.equal(await evaluate("document.querySelector('#start').disabled"), true);
    assert.equal(await evaluate("document.querySelector('#try-reason').getClientRects().length"), 0);
    assert.equal(await checked("#beginner-terms"), false);
    assert.equal(await checked("#beginner-cost"), false);
    assert.equal(await evaluate("document.querySelector('#beginner-confirm-start').disabled"), true);
    await capture("consent-narrow.png", 390);
    assert.equal(await evaluate("document.documentElement.scrollWidth<=innerWidth"), true);
    assert.equal(await evaluate("fixture.actions.filter(x=>x.message.action!=='status').length"), beforeOpen);
    await click("#beginner-terms"); await click("#beginner-confirm-start");
    assert.equal(await evaluate("fixture.actions.filter(x=>x.message.action==='prepare').length"), 0, "missing cost confirmation started preparation");
    await click("#beginner-back");
    assert.equal(await evaluate("document.querySelector('#start').getClientRects().length"), 0);
    assert.equal(await evaluate("document.querySelector('#start').disabled"), false);
    assert.equal(await evaluate("document.querySelector('#try-reason').getClientRects().length"), 0);
    await click("#nav-settings");
    await evaluate("document.querySelector('#technical-info').open=true;true");
    assert.equal(await evaluate("document.querySelector('#start').getClientRects().length > 0"), false);
    assert.equal(await evaluate("document.querySelector('#try-reason').getClientRects().length > 0"), false);
    await click("#nav-reception");
    // The existing nonbilling mock console stays at setup phase idle after
    // hangup. Its retained result must not strand the beginner journey.
    await evaluate(`fixture.emit({state:"ended",
      fields:{name:"確認済み: 前の模擬受付",purpose:"確認済み: 前の架空用件",callback:"辞退"},
      summary:{sip_bye_confirmed:true,end_reason:"local-bye",old_ai_gated:true,ai_finalization:"closed",
        fields:{name:"確認済み: 前の模擬受付",purpose:"確認済み: 前の架空用件",callback:"辞退"},
        identifiers:{call_record_id:"fixture-prior-mock"}}});fixture.priorMock=fixture.status;true`);
    assert.equal(await evaluate("document.querySelector('#beginner-start').hidden"), false, "mock hangup stranded beginner start");
    assert.equal(await evaluate("document.querySelector('#beginner-start').disabled"), false);
    await click("#beginner-results");
    assert.match(await text("#beginner-purpose"), /前の架空用件/);
    await click("#beginner-start");
    assert.equal(await checked("#beginner-terms"), false);
    assert.equal(await checked("#beginner-cost"), false);
    assert.equal(await evaluate("document.querySelector('#beginner-confirm-start').disabled"), true);
    assert.equal(await evaluate("fixture.actions.filter(x=>x.message.action==='prepare').length"), 0);
    await click("#beginner-back");
    // A setup runner may finish before exposing an incoming console. In that
    // case the public control still reports the previous mock, not this trial.
    await evaluate(`fixture.phase="finished";fixture.reply("status",true,{result:{reason:"error",
      finalization:"not-started",channel_end_confirmed:false,owned_pbx_stopped:false,connection_attempts:0}});true`);
    assert.match(await text("#journey-state"), /未確認|確認できません/);
    await assertHeaderState("unavailable incoming after mock");
    await click("#beginner-results");
    for (const id of ["name", "purpose", "callback"]) assert.equal(await text("#beginner-" + id), "未取得");
    await click("#nav-settings");
    assert.match(await evaluate("document.querySelector('#result-summary').textContent"), /前の架空用件/, "previous mock detail was discarded");
    await click("#nav-reception");
    assert.equal(await evaluate("fixture.status.summary.identifiers.call_record_id"), "fixture-prior-mock");
    await capture("unavailable-after-mock-desktop.png");
    assert.equal(await evaluate("document.querySelector('#beginner-reset').disabled"), true);
    await click("#result-unsaved-ack");
    assert.equal(await evaluate("document.querySelector('#beginner-reset').disabled"), false);
    await click("#beginner-reset");
    await evaluate("fixture.emit(fixture.priorMock);true");
    assert.equal(await evaluate("document.querySelector('#beginner-start').hidden"), false, "reset returned to an unusable mock result");
    await evaluate("fixture.now=Date.parse('2026-11-16T14:00:00Z');fixture.holdPrepare=true;renderJourney();true");
    await evaluate("document.querySelector('#api-private-proxy').checked=true;true");
    await click("#beginner-start"); await click("#beginner-terms"); await click("#beginner-cost"); await click("#beginner-confirm-start");
    await waitFor("fixture.actions.some(x=>x.message.action==='prepare')", "preparation not sent");
    assert.equal(await evaluate("document.querySelector('#beginner-results').hidden"), true, "preparation offered the previous mock as this trial's result");
    assert.equal(await evaluate("document.querySelector('#call-panel').getClientRects().length"), 0, "preparation displayed the prior mock call");
    assert.equal(await evaluate("document.querySelector('#mode-notice').getClientRects().length"), 0, "preparation displayed the prior mock mode");
    assert.equal(await evaluate("document.querySelector('#beginner-stop').getClientRects().length > 0"), true);
    assert.match(await text("#journey-state"), /接続・準備中/);
    assert.match(await text("#journey-next"), /中止できます/);
    assert.equal(await evaluate("fixture.microphoneRequests"), 0);
    await assertHeaderState("preparing");
    await capture("connecting-desktop.png");
    for (const width of [320, 390]) {
      await capture(`connecting-${width}.png`, width);
      assert.equal(await evaluate("document.documentElement.scrollWidth<=innerWidth"), true, "preparation overflows");
      assert.equal(await evaluate("document.querySelector('#call-panel').getClientRects().length"), 0);
      assert.equal(await evaluate("document.querySelector('#mode-notice').getClientRects().length"), 0);
      assert.equal(await evaluate("document.querySelector('#beginner-stop').getClientRects().length > 0"), true);
    }
    await click("#nav-settings"); await click("#journey-link");
    assert.equal(await evaluate("document.body.dataset.view"), "reception");
    assert.equal(await evaluate("document.querySelector('#call-panel').getClientRects().length"), 0);
    const cancelsBeforeConnecting = await evaluate("fixture.actions.filter(x=>x.message.action==='cancel').length");
    await click("#beginner-stop");
    await evaluate("fixture.holdPrepare=false;fixture.flush();true");
    assert.equal(await evaluate("fixture.actions.filter(x=>x.message.action==='start').length"), 0, "cancelled preparation started");
    assert.equal(await evaluate("fixture.actions.filter(x=>x.message.action==='cancel').length"), cancelsBeforeConnecting + 1);
    await evaluate("fixture.holdPrepare=true;true");
    await click("#beginner-start"); await click("#beginner-terms"); await click("#beginner-cost"); await click("#beginner-confirm-start");
    await evaluate("fixture.now=Date.parse('2026-11-16T14:59:59Z');fixture.holdPrepare=false;fixture.flush();true");
    assert.equal(await evaluate("fixture.actions.filter(x=>x.message.action==='start').length"), 0, "expiry during preparation started");
    assert.match(await text("#journey-state"), /開始できません/);
    assert.match(await text("#journey-next"), /期限切れ・不明/);
    assert.equal(await evaluate("document.querySelector('#api-start').disabled"), true);
    await click("#beginner-stop");
    await evaluate("fixture.now=Date.parse('2026-11-16T14:00:00Z');fixture.holdPrepare=true;renderJourney();true");
    await evaluate("document.querySelector('#api-private-proxy').checked=true;true");
    await click("#beginner-start"); await click("#beginner-terms"); await click("#beginner-cost"); await click("#beginner-confirm-start");
    // Changing the displayed selector after prepare must not change the
    // captured browser-caller route used by the current call.
    await evaluate("document.querySelector('#api-source').value='passive';fixture.holdPrepare=false;fixture.flush();true");
    await waitFor("fixture.actions.some(x=>x.message.action==='start')", "explicit start not sent");
    const sent = await evaluate("fixture.actions.filter(x=>x.message.action==='prepare').at(-1).message.settings");
    assert.deepEqual([sent.model, sent.voice, sent.backend, sent.backend_model, sent.elapsed, sent.usage],
      ["gpt-live-1", "harema", "responses", "gpt-6-luna", 300, 420]);
    assert.equal(sent.source, "external-pcm");
    assert.equal(sent.browser_audio, true);
    assert.equal(await evaluate("browserCallerSelected"), true);
    assert.equal(sent.managed_audio, false);
    assert.equal(sent.use_saved_key, true);
    assert.equal(sent.external_audio_consent, true);
    assert.equal(sent.external_cost_confirmed, true);
    assert.equal(sent.spec_reviewed, true);
    assert.equal(sent.live_consent, true);
    assert.equal(sent.backend_consent, true);
    assert.equal(sent.private_proxy, false);
    assert.equal(await evaluate("fixture.actions.filter(x=>x.message.action==='start').at(-1).message.nonce"), "fixture-nonce");
    assert.equal(await evaluate("fixture.microphoneRequests"), 0, "preparation or start acquired microphone");
    await evaluate(`fixture.setupPhase("running");fixture.emit({entrypoint:"incoming",incoming_mode:"live",connector_kind:"injected-test",
      state:"starting",asterisk:true,rust:true,binding:{call_record_id:"fixture-old-call",connection_generation:1,owner:"ai"},
      external_caller:{available:true,ready:false,counts:{}},history_save:"not-attempted",transcript_save:"open"});
      fixture.emit({entrypoint:"incoming",incoming_mode:"live",connector_kind:"injected-test",
      state:"starting",binding:{call_record_id:"fixture-call",connection_generation:1,owner:"ai"},
      external_caller:{available:true,ready:false,counts:{}},history_save:"not-attempted",transcript_save:"open"});true`);
    await waitFor("!document.querySelector('#beginner-mic').hidden", "microphone action unavailable");
    await capture("microphone-ready-desktop.png");
    await click("#beginner-mic");
    await waitFor("fixture.microphoneRequests===1 && document.querySelector('#caller-status').textContent.includes('接続中')", "fake microphone not connected");
    await evaluate(`fixture.emit({state:"mock-ai",target_attached:true,external_caller:{available:false,ready:true,counts:{}},
      private_proxy:{selected:false,available:false,revision:null,state:"idle",uncertain:false},
      transcript:{call_record_id:"fixture-call",connection_generation:1,revision:1,received_count:2,capacity:32,late_count:0,
        fragments:[{speaker:"assistant",ai_segment_id:"a",arrival_sequence:1,start_ms:1000,end_ms:2000,text:"ご用件を伺います。"},
                   {speaker:"caller",ai_segment_id:"b",arrival_sequence:2,start_ms:3000,end_ms:4000,text:"架空の用件です。"}]},
      fields:{name:"確認済み: 架空",purpose:"確認待ち: 用件",callback:"未取得"}});true`);
    assert.match(await text("#journey-state"), /応対中/);
    assert.equal(await evaluate("document.body.dataset.view"), "reception");
    assert.equal(await evaluate("document.querySelector('#private-proxy').closest('#call-panel') !== null && document.querySelector('#private-proxy').closest('#api-panel') === null"), true);
    assert.equal(await evaluate("document.querySelector('#private-proxy').hidden"), true);
    assert.equal(await evaluate("document.querySelector('#private-proxy-input').disabled"), true);
    assert.equal(await evaluate("document.querySelector('#call-panel').getClientRects().length > 0"), true);
    assert.equal(await evaluate("document.querySelector('#mode-notice').getClientRects().length"), 0);
    assert.equal(await evaluate("document.querySelector('#hangup').disabled"), false);
    assert.equal(await evaluate("document.querySelector('#stop').disabled"), false);
    assert.match(await text("#journey-next"), /相手役が用件を話せます/);
    assert.doesNotMatch(await text("#journey-next"), /AIに指示できます/);
    assert.match(await text("#beginner-stop"), /会話を終える/);
    assert.equal(await evaluate("document.querySelector('#beginner-start').hidden"), true);
    assert.equal(await evaluate("document.querySelector('#beginner-start-explanation').getClientRects().length"), 0);
    await assertHeaderState("conversation");
    assert.equal(await text("#mode-tag"), await text("#journey-state"));
    await evaluate(`fixture.control.onmessage({data:JSON.stringify({...fixture.status,
      binding:{call_record_id:"fixture-old-call",connection_generation:1,owner:"ai"},
      fields:{name:"古い通話",purpose:"古い用件",callback:"未取得"}})});
      fixture.control.onmessage({data:JSON.stringify({...fixture.status,
      binding:{call_record_id:"fixture-call",connection_generation:0,owner:"ai"},
      fields:{name:"古い世代",purpose:"古い用件",callback:"未取得"}})});true`);
    assert.match(await text("#field-name"), /架空/);
    assert.match(await text("#conversation-list"), /架空の用件/);
    await capture("conversation-desktop.png");
    await capture("call-desktop.png", 1360, "#call-panel");
    // Switching views cannot send an application action or lose the one
    // live stop control and state.
    const actionsBeforeNav = await evaluate("fixture.actions.filter(x=>x.message.action!=='status').length");
    await click("#nav-settings");
    assert.equal(await evaluate("document.querySelector('#beginner-stop').getClientRects().length > 0"), true);
    assert.match(await text("#activity-state"), /応対中/);
    await click("#nav-history");
    assert.equal(await evaluate("document.querySelector('#beginner-stop').getClientRects().length > 0"), true);
    assert.equal(await evaluate("fixture.actions.filter(x=>x.message.action!=='status').length"), actionsBeforeNav);
    assert.equal(await evaluate("fixture.microphoneRequests"), 1);
    await click("#activity-return");
    assert.equal(await evaluate("document.body.dataset.view"), "reception");
    await cdp("Emulation.setDeviceMetricsOverride", {width: 390, height: 1000, deviceScaleFactor: 1, mobile: false});
    assert.equal(await evaluate("document.documentElement.scrollWidth<=innerWidth"), true, "conversation header overflows");
    await capture("active-narrow.png", 390);
    // v0.2.18: the text proxy panel during an AI call, offered without any
    // choice beforehand; its charge is shown before the first send, at 390px.
    await evaluate(`fixture.emit({private_proxy:{selected:true,available:true,revision:0,state:"idle",held:false,uncertain:false}});true`);
    await waitFor("!document.querySelector('#private-proxy').hidden && !document.querySelector('#private-proxy-input').disabled", "proxy panel not offered");
    assert.match(await text("#private-proxy-cost"), /送ると、この内容と必要な会話文字がOpenAI（Responses）へ送られ、別に料金がかかります/);
    await evaluate(`const i=document.querySelector('#private-proxy-input');i.value='明日の午前中に折り返すと伝えて';i.oninput();true`);
    await cdp("Emulation.setDeviceMetricsOverride", {width: 390, height: 1000, deviceScaleFactor: 1, mobile: false});
    await evaluate("document.querySelector('#private-proxy').scrollIntoView();true");
    assert.equal(await evaluate("document.documentElement.scrollWidth<=innerWidth"), true, "proxy panel overflows at 390px");
    assert.equal(await evaluate("[...document.querySelectorAll('#private-proxy button')].every(b=>b.getBoundingClientRect().right<=innerWidth)"), true);
    await capture("proxy-panel-narrow.png", 390);
    const proxySends = await evaluate("fixture.actions.filter(x=>x.message.action==='proxy-send').length");
    await click("#private-proxy-send");
    assert.equal(await text("#private-proxy-send"), "料金に同意して送る");
    assert.match(await text("#private-proxy-cost"), /^初回だけ確認します。/);
    assert.equal(await evaluate("fixture.actions.filter(x=>x.message.action==='proxy-send').length"), proxySends);
    assert.equal(await evaluate("document.documentElement.scrollWidth<=innerWidth"), true, "cost confirmation overflows at 390px");
    await capture("proxy-cost-confirm-narrow.png", 390);
    await evaluate(`document.querySelector('#private-proxy-input').value='';fixture.emit({private_proxy:{selected:false,available:false,revision:null,state:"unavailable",uncertain:false}});true`);
    await evaluate("fixture.external.close();true");
    assert.match(await text("#journey-state"), /マイクの接続を確認できません/);
    await assertHeaderState("microphone disconnected");
    await click("#beginner-stop");
    assert.equal(await evaluate("fixture.tracksStopped"), 1, "stopping did not release the fake microphone");
    assert.equal(await evaluate("fixture.actions.filter(x=>x.message.action==='hangup').length"), 1);
    assert.match(await text("#journey-state"), /処理/);
    await assertHeaderState("ending");
    await capture("ending-desktop.png");
    await evaluate(`fixture.emit({state:"fault",target_attached:false,summary:{channel_observation:{ended:false},sip_bye_confirmed:true,end_reason:"end-unconfirmed",old_ai_gated:true,
      ai_finalization:"closed",fields:fixture.status.fields,identifiers:{call_record_id:"fixture-call"}},
      history_save:"not-attempted",transcript_save:"incomplete",external_caller:{available:false,ready:false,counts:{}}});
      fixture.setupPhase("finished");true`);
    assert.match(await text("#journey-state"), /会話が終わったか確認できません/);
    assert.match(await text("#call-state"), /終話未確認/);
    assert.equal(await evaluate("document.querySelector('[data-step=ended]').classList.contains('active')"), false);
    assert.equal(await evaluate("document.querySelector('#beginner-reset').disabled"), true);
    await capture("end-unconfirmed-desktop.png", 1360);
    await evaluate(`fixture.emit({state:"ended"});true`);
    assert.match(await text("#journey-state"), /会話が終わったか確認できません/);
    assert.match(await text("#call-state"), /終話未確認/);
    await evaluate(`fixture.emit({state:"ended",summary:{...fixture.status.summary,end_reason:"normal",channel_observation:{ended:true}}});true`);
    assert.match(await text("#journey-state"), /会話は終了しました/);
    assert.equal(await text("#call-state"), "終話");
    await assertHeaderState("ended");
    await click("#beginner-results");
    assert.equal(await evaluate("document.querySelector('#beginner-result').getClientRects().length > 0"), true);
    assert.match(await text("#beginner-save"), /保存は開始されていません/);
    assert.match(await text("#beginner-transcript-brief"), /未完了/);
    await click("#beginner-result details summary");
    assert.match(await text("#beginner-transcript"), /未完了/);
    assert.match(await text("#beginner-purpose"), /確認待ち/);
    assert.equal(await evaluate("document.querySelector('#private-proxy').hidden"), true);
    assert.equal(await evaluate("document.querySelector('#beginner-reset').disabled"), true);
    assert.match(await text("#beginner-history"), /今回の保存は未開始/);
    await capture("ended-unsaved-desktop.png");
    await evaluate(`fixture.emit({history_save:"failed",transcript_save:"failed"});true`);
    assert.match(await text("#beginner-save"), /失敗/);
    assert.match(await text("#beginner-transcript-brief"), /失敗/);
    assert.match(await text("#beginner-transcript"), /失敗/);
    assert.equal(await evaluate("document.querySelector('#beginner-reset').disabled"), true);
    assert.equal(await evaluate("document.querySelector('#api-reset').disabled"), true);
    assert.match(await text("#beginner-history"), /今回の保存は失敗/);
    await capture("save-failed-desktop.png", 1360, "#beginner-result");
    // A failed refresh keeps the last read receipt visible as stale and
    // disables edits until a fresh read has succeeded.
    await evaluate(`(async()=>{window.originalFixtureFetch=window.fetch;window.failFixtureHistory=false;
      window.fetch=async url=>String(url).startsWith('/reception-history') ?
        (window.failFixtureHistory ? {ok:false} : {ok:true,json:async()=>({last_write_status:'saved',records:[{
          call_record_id:'history-fixture',observed_at:'架空の日時',source:'injected-test',end_status:'ended',end_reason:'fixture',
          snapshot:'terminal',fields:{name:{state:'confirmed',value:'架空'},purpose:{state:'pending',value:'架空の搬入相談'},callback:{state:'missing'}},
          candidate_provenance:{purpose:{origin:'ai',quote_alignment:'unverified',revision:1,connection_generation:1,ai_segment_id:'fixture'}},
          handling:{status:'unhandled',revision:0},confirmations:{}}]})}) :
        String(url).startsWith('/reception-transcript/') ? {ok:true,json:async()=>({call_record_id:'history-fixture',status:'saved',
          coverage:{completeness:'unknown',human_gap:null},fragments:[{speaker:'caller',text:'架空の搬入相談です。',
            ai_segment_id:'fixture',arrival_sequence:1,start_ms:1000,end_ms:2000,received_after_gate:false}]})} : window.originalFixtureFetch(url);
      await refreshReceptionHistory();return true})()`);
    await click("#nav-history");
    await evaluate("document.querySelector('#history-list li details').open=true;true");
    assert.match(await text("#history-list"), /架空/);
    assert.match(await text("#history-list"), /相手が確認済み.*AI候補・未確認/s);
    assert.doesNotMatch(await text("#history-list"), /会話文字との一致は未確認/);
    assert.match(await text("#history-list li > details > details > summary"), /受付項目の確認状態の詳細/);
    assert.equal(await evaluate("document.querySelectorAll('#history-list li > details > details').length"), 1);
    assert.match(await text("#history-list"), /確認根拠の保存なし/);
    await click("#history-list li > details > details > summary");
    assert.match(await text("#history-list"), /AI候補・相手未確認.*会話文字との一致は未確認/s);
    await click(".history-transcript-button");
    await waitFor("document.querySelector('.history-transcript')?.innerText.includes('架空の搬入相談')", "synthetic transcript unavailable");
    assert.match(await text("#history-list"), /会話文字は保存済み/);
    await capture("ai-candidate-history.png", 1360, "#reception-history");
    await evaluate("(async()=>{window.failFixtureHistory=true;await refreshReceptionHistory();return true})()");
    assert.match(await text("#history-status"), /最新の履歴を読み込めません/);
    assert.match(await text("#history-list"), /架空/);
    assert.equal(await evaluate("document.querySelector('#history-list select').disabled"), true);
    await capture("history-unconfirmed-desktop.png", 1360, "#reception-history");
    await evaluate("(async()=>{window.fetch=window.originalFixtureFetch;await refreshReceptionHistory();return true})()");
    await click("#nav-reception");
    await evaluate(`fixture.emit({history_save:"saved",transcript_save:"saved",fields:{name:"確認済み: 架空",purpose:"確認済み: 用件",callback:"辞退"}});true`);
    assert.match(await text("#beginner-save"), /保存されました/);
    assert.match(await text("#beginner-transcript"), /保存済み/);
    await evaluate(`fixture.emit({fields:{name:"確認済み: 架空",purpose:"確認待ち: 架空の搬入相談",callback:"辞退"},
      candidate_provenance:{purpose:{origin:"ai",quote_alignment:"unverified",revision:1,
        connection_generation:1,ai_segment_id:"fixture"}}});true`);
    assert.match(await text("#beginner-purpose"), /AI候補・未確認/);
    assert.match(await text("#beginner-name"), /確認済み/);
    await capture("saved-desktop.png");
    await click("#beginner-reset");
    await evaluate("fixture.holdMic=true;true");
    await click("#beginner-start"); await click("#beginner-terms"); await click("#beginner-cost"); await click("#beginner-confirm-start");
    await evaluate(`fixture.setupPhase("running");fixture.emit({entrypoint:"incoming",incoming_mode:"live",connector_kind:"injected-test",
      state:"starting",binding:{call_record_id:"fixture-pending-mic",connection_generation:2,owner:"ai"},
      external_caller:{available:true,ready:false,counts:{}},history_save:"not-attempted",transcript_save:"open"});true`);
    await click("#beginner-mic");
    await waitFor("typeof fixture.resolveMic==='function'", "fake pending microphone request missing");
    await click("#beginner-stop");
    await evaluate("fixture.resolveMic();true");
    await waitFor("fixture.tracksStopped===2", "late microphone grant was not released after cancellation");
    await evaluate("fixture.holdMic=false;true");
    await evaluate("fixture.failPrepare=true;document.querySelector('#api-key').value='synthetic-replacement-key';true");
    await click("#beginner-start"); await click("#beginner-terms"); await click("#beginner-cost"); await click("#beginner-confirm-start");
    assert.match(await text("#journey-state"), /完了できません/);
    assert.equal(await evaluate("fixture.actions.filter(x=>x.message.action==='prepare').at(-1).message.settings.use_saved_key"), false);
    assert.equal(await evaluate("document.querySelector('#api-key').value"), "");
    assert.equal(await evaluate("fixture.actions.filter(x=>x.message.action==='start').length"), 2);
    assert.equal(await evaluate("fixture.actions.some(x=>x.message.action==='reconcile-budget')"), false);
    await capture("failure-desktop.png");
    assert.equal(await evaluate("document.querySelector('#beginner-start').hidden"), true);
    await click("#beginner-acknowledge");
    await evaluate("fixture.throwPrepare=true;true");
    await click("#beginner-start"); await click("#beginner-terms"); await click("#beginner-cost"); await click("#beginner-confirm-start");
    assert.equal(await evaluate("fixture.throwPrepare"), false);
    assert.equal(await evaluate("document.querySelector('#journey-state').getClientRects().length > 0"), true);
    assert.match(await text("#journey-state"), /開始の準備を送信できませんでした/);
    assert.equal(await evaluate("document.querySelector('#journey-next').getClientRects().length > 0"), true);
    assert.match(await text("#journey-next"), /画面との接続を確認してください/);
    assert.equal(await evaluate("setupBusy"), false);
    await evaluate(`fixture.phase="prepared";fixture.reply("prepare",true,{preparation_nonce:"other-nonce",
      budget:{mode:"external-self-confirmation",allowed:true,reason:"external_confirmation"}});true`);
    assert.equal(await evaluate("fixture.actions.filter(x=>x.message.action==='start').length"), 2, "a failed send authorized a later preparation");
    // Normal mode uses the actual page and a synthetic server after the old
    // deadline. No current service, API or real microphone is accessed.
    await evaluate(`fixture.phase="idle";fixture.now=Date.parse("2026-11-18T00:00:00Z");
      fixture.reply("reset",true,{budget:{mode:"external-self-confirmation",allowed:false,reason:"price_expired"},
        browser_user_budget:{mode:"browser-user-operation",allowed:true,reason:"user_confirmation",monetary_cap_guaranteed:false}});
      fixture.status=makeStatus();fixture.emit();true`);
    assert.match(await evaluate("document.querySelector('#beginner-expiry').textContent"), /有料.*アプリ外.*金額上限を保証しません/);
    assert.doesNotMatch(await evaluate("document.querySelector('#beginner-expiry').textContent"), /期限|2026/);
    const oldStarts = await evaluate("fixture.actions.filter(x=>x.message.action==='start').length");
    await capture("normal-idle-desktop.png");
    const oldPrepares = await evaluate("fixture.actions.filter(x=>x.message.action==='prepare').length");
    const oldMics = await evaluate("fixture.microphoneRequests");
    await click("#beginner-start");
    await capture("normal-consent-desktop.png");
    await click("#beginner-terms");
    assert.equal(await evaluate("document.querySelector('#beginner-confirm-start').disabled"), true);
    assert.equal(await evaluate("fixture.actions.filter(x=>x.message.action==='prepare').length"), oldPrepares);
    await click("#beginner-cost"); await click("#beginner-confirm-start");
    await waitFor(`fixture.actions.filter(x=>x.message.action==='start').length===${oldStarts + 1}`, "normal start not sent");
    assert.equal(await evaluate("fixture.actions.filter(x=>x.message.action==='prepare').at(-1).message.settings.budget_mode"), "browser-user-operation");
    assert.equal(await evaluate("fixture.actions.filter(x=>x.message.action==='start').at(-1).message.nonce"), "fixture-nonce");
    assert.equal(await evaluate("fixture.microphoneRequests"), oldMics);
    await capture("normal-after-old-expiry.png", 1360);
    await evaluate("fixture.control.close();true");
    assert.match(await text("#journey-state"), /画面との接続を確認できません/);
    await assertHeaderState("control disconnected");
    if (!process.argv.includes("--fixture-only")) {
    // Compare only the three public assets, then open the served page in this
    // disposable profile. Its setup socket reads one real ready event, passes
    // only the non-sensitive projection to the UI, and never sends an action.
    // Control/history are synthetic so neither personal records nor call text
    // can appear in the capture.
    for (const [url, name] of [["/", "index.html"], ["/app.js", "app.js"], ["/style.css", "style.css"]]) {
      const response = await fetch(`http://127.0.0.1:8765${url}`, {signal:AbortSignal.timeout(5000)});
      assert.equal(response.status, 200, `served ${url}`);
      const received = Buffer.from(await response.arrayBuffer());
      const source = fs.readFileSync(path.join(root, "web", name));
      assert(received.equals(source), `served ${url} differs from the current source`);
      console.log(`PASS: served ${url} matches source sha256=${crypto.createHash("sha256").update(received).digest("hex")}`);
    }
    const safeServedBootstrap = `
(() => {
  const NativeWebSocket = window.WebSocket;
  const idle = {type:"status",state:"idle",entrypoint:"mock",incoming_mode:"mock",
    human:{ready:false,mode:"synthetic",to_browser:0,from_browser:0,played_frames:0},
    fields:{name:"未取得",purpose:"未取得",callback:"未取得"},handoff:"未要求",ai:"fixture",events:[],
    binding:null,summary:null,asterisk:false,rust:false,ai_packets:0};
  window.safeSentToService = 0;
  class SafeSocket {
    static OPEN = 1;
    constructor(url) {
      this.url=url; this.readyState=0;
      if (url === "ws://127.0.0.1:8765/setup") {
        const real = new NativeWebSocket(url);
        real.send = () => { window.safeSentToService++; throw new Error("real setup sends are disabled"); };
        real.onmessage = ({data}) => {
          const e=JSON.parse(data);
          if (e.type !== "ready") return;
          const b=e.budget || {};
          const projection={type:"ready",phase:e.phase,key_state:e.key_state,test_backend:e.test_backend,
            budget:{mode:b.mode,allowed:b.allowed,reason:b.reason}};
          window.safeProjection=projection;
          this.readyState=1;
          this.onmessage?.({data:JSON.stringify({...projection,token:"fixture-token"})});
          real.close();
        };
        real.onerror = () => { window.safeSetupError=true; };
      } else if (url.endsWith("/control")) {
        setTimeout(() => { this.readyState=1; this.onopen?.(); this.onmessage?.({data:JSON.stringify(idle)}); }, 0);
      } else {
        window.safeSetupError=true;
      }
    }
    send() { /* No application action is forwarded to the real service. */ }
    close() { this.readyState=3; }
  }
  window.WebSocket=SafeSocket;
  window.fetch=async url => ({ok:true,json:async()=>String(url).startsWith("/reception-history") ?
    {records:[],last_write_status:"none"} : idle});
})();`;
    await cdp("Page.addScriptToEvaluateOnNewDocument", {source:safeServedBootstrap});
    await cdp("Page.navigate", {url:"http://127.0.0.1:8765/"});
    await waitFor("!!window.safeProjection || !!window.safeSetupError", "served setup ready unavailable");
    assert.equal(await evaluate("!!window.safeSetupError"), false, "served setup connection failed");
    await waitFor("document.querySelector('#connection').textContent.includes('接続済み')", "synthetic control projection unavailable");
    const projection = await evaluate("window.safeProjection");
    assert.equal(projection.type, "ready");
    if (projection.phase === "prepared" && !projection.test_backend &&
        projection.budget?.allowed === false && projection.budget.reason === "already_used") {
      await waitFor("document.querySelector('#journey-state').textContent.includes('別の画面で準備中')", "served projection not rendered");
      assert.match(await text("#journey-next"), /単回枠は使用済み.*キーを再入力しても解除されません/);
      assert.equal(await evaluate("document.querySelector('#api-cancel').disabled"), true);
      assert.equal(await evaluate("document.querySelector('#api-start').disabled"), true);
    } else if (projection.phase === "idle" && !projection.test_backend &&
               projection.budget?.allowed === false && projection.budget.reason === "already_used") {
      await waitFor("document.querySelector('#journey-state').textContent.includes('開始できません')", "served used-slot projection not rendered");
      assert.match(await text("#journey-next"), /単回枠は使用済み.*キーを再入力しても解除されません/);
      assert.equal(await evaluate("document.querySelector('#beginner-confirm-start').disabled"), true);
    } else if (projection.phase === "idle" && !projection.test_backend &&
               projection.budget?.allowed === false && projection.budget.reason === "runtime_changed") {
      await waitFor("document.querySelector('#journey-state').textContent.includes('開始できません')", "served runtime refusal not rendered");
      assert.match(await text("#journey-next"), /実行環境の変更が検出/);
      assert.equal(await evaluate("document.querySelector('#beginner-confirm-start').disabled"), true);
    }
    assert.equal(await evaluate("window.safeSentToService"), 0);
    await capture("served-safe-ready-projection.png", 1360);
    console.log(`PASS: served page safe setup projection ${JSON.stringify(projection)}; control/history synthetic, no application action sent.`);
    }
    console.log(`PASS: isolated real-browser beginner flow, cancellation, fake microphone, unsaved/saved/failed results, expiry and failure. Captures: ${run}`);
    completed = true;
    await cdp("Browser.close").catch(() => {});
  } finally {
    ws?.close();
    if (proc.exitCode === null && proc.signalCode === null) {
      await Promise.race([new Promise(resolve => proc.once("exit", resolve)), delay(5000)]);
      if (proc.exitCode === null && proc.signalCode === null) {
        proc.kill();
        await Promise.race([new Promise(resolve => proc.once("exit", resolve)), delay(5000)]);
      }
    }
    // The disposable profile must never hold a synced account.
    // Edge creates an empty "Sync Data" store even with sync disabled; a
    // signed-in account shows as an e-mail in Preferences or as Nigori.bin.
    const synced = ["Nigori.bin", "Bookmarks"].filter(name => fs.existsSync(path.join(profile, "Default", name)));
    try {
      const prefs = fs.readFileSync(path.join(profile, "Default", "Preferences"), "utf8");
      if (/"email"\s*:\s*"[^"]+@/.test(prefs)) synced.push("signed-in account");
    } catch {}
    // The disposable profile is removed after every run, also on failure;
    // only a browser that may still be running keeps it.
    if (proc.exitCode !== null || proc.signalCode !== null) {
      fs.rmSync(profile, {recursive: true, force: true, maxRetries: 5, retryDelay: 200});
      console.log("Fixture profile removed: " + profile);
    } else
      console.warn(`Browser exit unconfirmed; fixture profile retained: ${profile}`);
    if (synced.length && completed)
      throw new Error("isolated Edge profile was signed in or synced (" + synced.join(", ") + ")");
    await new Promise(resolve => server.close(resolve));
  }
}
// The registered Windows command includes the actual-browser regression.
// --unit-only keeps the original transport-free VM check usable elsewhere.
if (process.argv[2] === "--browser" || (!process.argv[2] && process.platform === "win32")) {
  const captureRoot = process.argv[2] === "--browser" ? process.argv[3] : path.join(require("node:os").tmpdir(),
    "opencode", "denwamate-windows-v5-a0744961", "ui-beginner-20261115");
  Promise.all([historyCoverageCheck, recoveryCheck, customerResultCheck, beginnerBrowserRegression(captureRoot)])
    .then(() => console.log(`ELAPSED: ${(Number(process.hrtime.bigint() - startedAt) / 1e9).toFixed(3)}s`))
    .catch(error => { console.error(error); process.exitCode = 1; });
} else {
  Promise.all([historyCoverageCheck, recoveryCheck, customerResultCheck]).then(() => {
    if (process.argv[2] !== "--unit-only") console.log("SKIP: real-browser UI regression requires --browser and an installed browser on this platform.");
    console.log(`ELAPSED: ${(Number(process.hrtime.bigint() - startedAt) / 1e9).toFixed(3)}s`);
  }).catch(error => { console.error(error); process.exitCode = 1; });
}
