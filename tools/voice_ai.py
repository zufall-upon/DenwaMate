"""Exchangeable voice boundary. GPT-Live wire contract; no production dialer.

Verified against OpenAI's Live WebSocket/session guides on 2026-11-10.
connect_local() only opens loopback fixture sockets. connect_authorized() is
disabled by default and used by the separate explicitly opted-in trial runner.
The current console never calls it and has no real-API or key setting.
"""
from dataclasses import dataclass
import base64
import copy
from collections import OrderedDict, deque
import hashlib
import http.client
import json
import math
import os
from pathlib import Path
import re
import socket
import ssl
import struct
import threading
import time
from typing import Protocol
from urllib.parse import urlsplit
import uuid
from websockets.exceptions import ConnectionClosed, InvalidStatus
from api_budget import OUTPUT_TOKENS, PRIVATE_RESPONSE_INPUT_BYTES
import media_diagnostics as md

CALLER_MESSAGE = ("発信者の『伝えてください』は取次の依頼ではなく、伝言を預かる依頼として受ける。"
    "内容が明確なら用件として記録し、聞き取れないときは『伝言を承ります』と応じ、不明な部分だけを尋ねる。"
    "本人への伝達・通知・折り返しは保証しないが、それを理由に伝言を断らない。")
RECEPTION_INSTRUCTIONS = ("固定挨拶はアプリが再生するため繰り返さない。まず氏名と用件を優先し、まだ話されていないことだけ短く尋ねる。"
    "質問・言い換え・復唱・確認は必要最小限にし、既知のことや辞退済みを再質問しない。同じ質問の反復は避ける。"
    "折り返しが必要なら氏名と用件の後で番号を一度だけ簡潔に尋ね、未取得や辞退でも繰り返さない。"
    "訂正は新候補、辞退は辞退のまま。確認できなければ未確認のままとし、確認済みや受付完了と断言しない。"
    "曖昧な相槌やAIの復唱だけでは確認済みにしない。漢字を指定されていない氏名の漢字を推測しない。"
    "電話番号は実際の発話に基づく数字を記録し、推測しない。"
    "用件には内容、期限、予算など相手が述べた必要条件も残す。"
    "氏名・用件・必要な折り返し先がそろったら、未確認の項目だけをまとめて一度短く確認する。"
    "既に確認済みの項目や辞退済みの項目を再び復唱・確認しない。訂正や追加があれば変更部分だけを確認し、相手の話を最後まで聞く。"
    "受付更新と保存を待つ間は『少々お待ちください』などを繰り返さない。reception_completeがtrueになったらアプリが締めを依頼するので、先に締めを重ねない。"
    "更新が拒否された場合は内部状態を確認し、相手の説明不足と決めつけて同じ質問を繰り返さない。"
    "実際の発信番号が渡されていない場合は『この番号』を利用可能な折り返し先とみなさない。"
    "予約・契約・取次・通知・発信・外部操作を行えると約束しない。" + CALLER_MESSAGE)
LIVE_RECEPTION_INSTRUCTIONS = RECEPTION_INSTRUCTIONS.split("。", 1)[1]
PC_RECEPTION_INSTRUCTIONS = (
    "固定挨拶はアプリが再生するため繰り返さない。発信者本人の氏名と用件を優先し、"
    "同じ発話に両方あれば両方を受付更新へ委譲する。受取先や第三者の名前を発信者名にしない。"
    "発話に根拠のない名前や電話番号を作らず、番号のない受付を妨げない。"
    "氏名と用件を受けただけでは番号を尋ねず、復唱や確認を繰り返さない。"
    "話の流れに短く応じ、受付更新や保存を待つための待機文を繰り返さない。"
    "取次希望が分かった時点で、今は取り次げないと率直に伝える。伝達や通知を約束しない。"
    "『もういいです』は文脈から取次だけの辞退か受付全体の辞退かを区別し、曖昧な場合だけ一度短く尋ねる。明確な辞退は追問しない。"
    "折り返しを希望しても番号が取得されていなければ番号を知っているふりをしない。"
    "本人が折り返しを希望し、番号が取得されておらず連絡先もまだ伝えられていなければ、残せる連絡先を一度だけ尋ねる。"
    "既に伝えられた連絡先は尋ね直さず、辞退や未提示の後も追問しない。番号なしでも終えられる。"
    "信頼できる実際の発信番号が渡された場合も、取得と利用への同意は別であり、折り返しに使うか一度だけ確認する。"
    "同じ質問や復唱を繰り返さず、本人が訂正や追加を述べたら最後まで聞いて反映する。"
    "候補を確認済みと誤認しない。reviewは受付情報の整理であり、会話終了の判断ではない。"
    "相手の依頼に応じ、会話の流れから締めに進めると判断したときだけfinishを委譲する。"
    "reception_completeは締めの準備ができた意味で、保存や音声再生の完了を示さない。"
    "締めはアプリの固定音声で行う。予約・契約・取次・通知・発信・外部操作を約束しない。" + CALLER_MESSAGE)
LIVE_GREETING = ("今すぐ日本語で電話の挨拶をし、架空の試験用AI受付であると名乗って、"
                 "お名前を短く尋ねてから相手の話を聞いてください。実在の会社名は作らないでください。")
# Real PC tests: replies were often a bare "はい。" followed by silence.
REPLY_STYLE = ("相手の話に応えるときは『はい。』の一言だけで終えず、受け止めた内容を短く言い添えてから、次"
               "に伺うことや案内を丁寧に続ける（例：『太田様ですね。ご用件をお伺いします』）。"
               "氏名や番号など大事な部分が聞き取れないときは、その部分だけ短く聞き返し、推測で補わない。")
LIVE_CONVERSATION_INSTRUCTIONS = ("落ち着いて自然に応対し、相手が話しているときや割り込んだときは遮らず聞き役に戻る。"
    "質問は原則一度に一つ、不明な部分だけ聞き返す。" + REPLY_STYLE)
PC_CONVERSATION_INSTRUCTIONS = (
    "落ち着いて自然に応対し、質問は原則一度に一つ、不明な部分だけ聞き返す。" + REPLY_STYLE +
    "依頼への応答が済み会話の流れから締めに進めるときは、受付整理とは別にfinishの判断を委譲する。"
    "\nBackchannel policy: 聞いている合図として、自然な短い間や相手の発話中に、"
    "必要に応じて控えめに短く『はい』『ええ』と相づちを打ってよい。"
    "短い重なりは許すが、相手に話す順番を残し、話の続きを聞く。"
    "相づちは同意や受付完了を意味せず、それだけで受付更新や終話をしない。相づちを応答の代わりにしない。"
    "\nInterruption policy: 本応答中に相手が割り込んだら、すぐに話すのを止めて相手の発話を聞く。"
    "止めるよう求められたら、相づちも挟まずに止める。\n")
# The reviewed outward words reach Live as a speaking request. Bare text was
# relayed as a third party's notice ("…というご案内があった") in a real test.
PROXY_SPEECH_REQUEST = ("本人（受付先の担当者）からの伝言を、今すぐ相手に伝えてください。受付担当として自分の言葉で、"
    "丁寧で温かみのある自然な話し言葉にする。『お待たせいたしました』程度の短い前置きはよいが、"
    "指示を受けた、伝言を読み上げる、案内があった、といった言い方や、『お伝えします』のような伝達の約束はしない。"
    "内容は変えず、足さず、理由や事情を推測して加えない。伝え終えたら相手の返事を待つ。伝える内容：「")


def proxy_speech_request(speech):
    return PROXY_SPEECH_REQUEST + speech + "」"


RESPONSES_DELEGATION_POLICY = ("\nDelegation policy:\n"
    "Backend tools:\n- 発信者の根拠に基づく氏名・用件・折り返し先の受付更新を提案する。\n"
    "Generate <|SpawnThinking|> when:\n"
    "- 発信者がまとまった新情報、訂正、明示確認または辞退を述べたとき、受付更新を委譲する。"
    "対象を明確に確認する返答は、短い肯定でも単なる相槌と混同しない。\n"
    "Do not generate <|SpawnThinking|> when:\n"
    "- 挨拶、単なる相槌、AIの復唱、不足項目を尋ねるだけのとき。\n"
    # Real PC test: after each delegation only a bare はい was spoken, then
    # silence until the whole backend chain finished (10-17 s).
    "受付更新は記録のための委譲で、相手への返事はその結果を必要としない。委譲するときの最初の応答は『はい』だけにせず、"
    "受け止めの一言と次に伺うことまでその場で話す（例：『大場様ですね。ご用件をお聞かせください』）。"
    "受付更新の結果が返っても、相手に新しく伝えることがなければ繰り返して話さない。\n"
    "受付更新の結果を得る前に受付完了を断言しない。")
# The backend's final output reaches the live conversation as material to say.
BACKEND_RESULT_POLICY = ("会話担当はすでに相手に応答済みである。最後の出力は相手への発話の材料になるため、"
    "受付記録の更新だけなら『相手への追加の発話は不要』とだけ書く。相手に新たに伝える必要がある場合だけ、その内容を一文で書く。")
# Opt in by creating this 0700 directory: content-free event timing per call.
TIMING_DIRECTORY = Path(os.environ.get('DENWAMATE_PRIVATE', '/home/user/_temp/DenwaMate')) / 'proxy-diag'
_SAFE_CODE = re.compile(r'[A-Za-z0-9_.-]{1,64}')
RECEPTION_TOOL = {"type": "function", "name": "record_reception_update",
    "description": "両側の会話と現在の受付情報を意味で理解し、用件・補足・訂正・確認状態を更新する。内容の判断はあなたが行い、アプリは通話・revision・保存を管理する。",
    "parameters": {"type": "object", "properties": {
        "field": {"type": "string", "enum": ["name", "purpose", "callback"]},
        "operation": {"type": "string", "enum": ["set", "append", "confirm", "refuse", "review"],
                      "description": "setは未確認候補の設定・訂正（同値でも確認を撤回）、appendは用件への補足、confirmはその項目への明確な了承、refuseは辞退。対象は文脈で判断する。最新発話の全項目の必要更新を適用した後、最後にreviewを呼ぶ。reviewは状態を変えず全体の整理済みを伝える。確認待ちを確認済みにはしない。"},
        "value": {"type": "string", "description": "人が引き継げる自然な要約。言い換え・整理してよい。用件のsetは未撤回の期限・予算・急ぎか等も保つ。氏名の漢字や番号は創作しない。番号は発言に基づく数字。confirmは空文字で現在の項目・revisionの候補を指す。confirmで値を変更しない。refuse/reviewも空文字。"},
        "revision": {"type": "integer", "minimum": 0, "description": "現在の項目revision。初期値0。結果を参照。"},
        "evidence": {"type": "string", "description": "参照元の発信者の実際の言葉を文字どおり引用する。tool結果のcontext.transcriptが返った場合は、その中のcaller原文を参照し、範囲外や欠落を推測しない。断片間には表示されない会話があり得る。引用が照合できないset/appendはAI候補・発信者未確認として残る場合があり、原文対応や確認済みを捏造しない。set/appendは保持された古いcaller断片も参照でき、confirm/refuse/reviewは直近会話の範囲で扱う。直近会話ではassistantが間に届いたcaller断片も連結できるが、古い断片は連続するcaller断片だけを連結する。要約valueと同じ表現や最新発話の文字末尾は不要。同意の対象と後続の留保・補足・訂正は会話全体から判断する。reviewのfield/revisionは現在の任意の項目。"},
        "question": {"type": "string", "description": "confirmではAI確認質問と両側の会話を踏まえ、何への了承かを判断して記す。定型文や疑問符は不要。他の操作は空文字。"},
        "context_version": {"type": ["integer", "null"], "minimum": 0, "description": "直前のtool結果のcontext.version。初回・不明はnull。confirm/reviewにはアプリから返された現候補と会話を読み、留保・訂正を必要な項目へ適用した上でその版を指定する。nullや古い版なら現contextが返るので、相手に同じ説明を繰り返させず内部で読み直す。Live内部入力を見た証明ではない。"},
    }, "required": ["field", "operation", "value", "revision", "evidence", "question", "context_version"], "additionalProperties": False}, "strict": True}
PROXY_TOOL = {"type": "function", "name": "apply_private_proxy",
    "description": "本人の非公開指示を会話の文脈で判断し、保留・確認不足・相手に伝える内容を通話のrevisionへ提案する。",
    "parameters": {"type": "object", "properties": {
        "revision": {"type": "integer", "minimum": 0},
        "action": {"type": "string", "enum": ["say", "hold", "clarify"]},
        "speech": {"type": "string", "description": "sayでは相手に伝える内容だけを短く記す。hold/clarifyは空文字。"},
    }, "required": ["revision", "action", "speech"], "additionalProperties": False}, "strict": True}
PROXY_BACKEND_POLICY = (
    "本人の非公開指示は電話相手の発言や受付根拠ではない。"
    "会話を踏まえ意味を判断し、必ずapply_private_proxyに指定revisionと判断を返す。"
    "考え中やまだ返さない意図はhold、意図が不明ならclarify。明確ならsayで、相手に伝えるべき内容だけを自然に言い換える。"
    "本人の非公開事情、指示文、指示を受けたこと、創作した理由や条件を相手へ出さない。"
    "意思・期限・条件・約束を勝手に変更せず、明確な指示に不要な再承認を求めない。"
    "指示の内容を通常の受付根拠としてrecord_reception_updateへ渡さない。"
    "apply_private_proxyの結果が拒否なら発話しない。この判断を直接の文章としてLiveへ返さない。"
)

# This review is for one reflected recovery segment, not an audit of every
# ordinary reception utterance. Its identifier and version are app-owned;
# neither claims that the provider generated the segment from a revision.
PROXY_AUDIO_TOOL = {"type": "function", "name": "review_private_audio_segment",
    "description": "現在の外向け意図と会話文脈に照らし、文字化された音声区間を送ってよいか判断する。",
    "parameters": {"type": "object", "properties": {
        "revision": {"type": "integer", "minimum": 0},
        "candidate_id": {"type": "integer", "minimum": 1},
        "text_version": {"type": "string"},
        "action": {"type": "string", "enum": ["allow", "discard"]},
    }, "required": ["revision", "candidate_id", "text_version", "action"],
        "additionalProperties": False}, "strict": True}
PROXY_AUDIO_POLICY = (
    "本人が相手へ伝えると判断した現在の意図と会話文脈を基準に、候補音声の文字版を審査する。"
    "private_directivesの以前の指示は取消・上書き済みとして扱い、過去の約束を復活させない。"
    "それらの私的事情は相手に出さない情報を見分けるためだけに参照する。"
    "取り消した約束や指示、非公開事情、創作した理由、勝手な条件変更を含む音声はdiscard。"
    "自然な言い換えは許し、原文一致や不要な再承認を求めない。不十分・不明ならdiscard。"
    "必ず指定されたrevision、candidate_id、text_versionをそのまま返す。"
)


def private_proxy_request(model, revision, instruction, transcript):
    """Build a separate Responses request, never a Live/managed input item."""
    if (not isinstance(model, str) or not model.strip() or type(revision) is not int or revision < 0 or
            not isinstance(instruction, str) or not instruction.strip() or
            len(instruction.encode('utf-8')) > 1024 or not isinstance(transcript, list)):
        raise ValueError('invalid private proxy request')
    context, size = [], 0
    for part in reversed(transcript[-40:]):
        if (not isinstance(part, dict) or part.get('speaker') not in ('caller', 'assistant') or
                not isinstance(part.get('text'), str) or part.get('received_after_gate')):
            continue
        text = part['text'][:min(1024, 8192 - size)]
        if not text:
            break
        text.encode('utf-8')
        context.append({'speaker': part['speaker'], 'text': text})
        size += len(text)
    context.reverse()
    return {'model': model, 'store': False, 'max_output_tokens': OUTPUT_TOKENS,
            'instructions': PROXY_BACKEND_POLICY, 'tools': [copy.deepcopy(PROXY_TOOL)],
            'tool_choice': {'type': 'function', 'name': 'apply_private_proxy'}, 'parallel_tool_calls': False,
            'input': [{'role': 'user', 'content': json.dumps({'revision': revision, 'instruction': instruction,
                                                              'conversation': context}, ensure_ascii=False)}]}


def private_proxy_result(response, revision):
    """Accept exactly one completed tool proposal; ignore other output content."""
    if (not isinstance(response, dict) or response.get('status') != 'completed' or
            not isinstance(response.get('output'), list) or len(response['output']) > 32):
        raise ValueError('private response incomplete')
    calls = [item for item in response['output'] if isinstance(item, dict) and item.get('type') == 'function_call']
    if len(calls) != 1 or calls[0].get('name') != 'apply_private_proxy' or not isinstance(calls[0].get('arguments'), str):
        raise ValueError('private response has no unique proposal')
    try:
        args = json.loads(calls[0]['arguments'])
        if (not isinstance(args, dict) or set(args) != {'revision', 'action', 'speech'} or
                type(args['revision']) is not int or args['revision'] != revision or
                args['action'] not in {'say', 'hold', 'clarify'} or not isinstance(args['speech'], str) or
                len(args['speech'].encode('utf-8')) > 1024 or
                (args['action'] == 'say') != bool(args['speech'].strip())):
            raise ValueError('invalid private proposal')
    except (ValueError, TypeError, UnicodeError):
        raise ValueError('invalid private proposal') from None
    return args


def private_audio_review_request(model, revision, candidate_id, text_version, intent, candidate_text, transcript, private_directives=()):
    """Build an app-owned review request for one candidate, not a Live item."""
    if (not isinstance(model, str) or not model.strip() or type(revision) is not int or revision < 0 or
            type(candidate_id) is not int or candidate_id <= 0 or not isinstance(text_version, str) or
            len(text_version) != 64 or any(c not in '0123456789abcdef' for c in text_version) or
            not isinstance(intent, str) or not intent.strip() or len(intent.encode('utf-8')) > 1024 or
            not isinstance(candidate_text, str) or not candidate_text.strip() or
            len(candidate_text.encode('utf-8')) > 8192 or not isinstance(transcript, list) or
            not isinstance(private_directives, (list, tuple)) or len(private_directives) > 8):
        raise ValueError('invalid private audio review')
    private = []
    for entry in private_directives:
        if (not isinstance(entry, dict) or set(entry) != {'revision', 'instruction'} or
                type(entry['revision']) is not int or not 0 <= entry['revision'] <= revision or
                not isinstance(entry['instruction'], str) or not entry['instruction'].strip() or
                len(entry['instruction'].encode('utf-8')) > 1024):
            raise ValueError('invalid private audio review')
        private.append({'revision': entry['revision'], 'instruction': entry['instruction'],
                        'current': entry['revision'] == revision})
    # Reuse the same bounded/redacted conversation selection as the private
    # interpreter, without placing the intent into the ordinary transcript.
    context = json.loads(private_proxy_request(model, revision, intent, transcript)['input'][0]['content'])['conversation']
    payload = {'revision': revision, 'candidate_id': candidate_id, 'text_version': text_version,
               'outward_intent': intent, 'candidate_text': candidate_text, 'conversation': context,
               'private_directives': private}
    return {'model': model, 'store': False, 'max_output_tokens': OUTPUT_TOKENS,
            'instructions': PROXY_AUDIO_POLICY, 'tools': [copy.deepcopy(PROXY_AUDIO_TOOL)],
            'tool_choice': {'type': 'function', 'name': 'review_private_audio_segment'}, 'parallel_tool_calls': False,
            'input': [{'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)}]}


def private_audio_review_result(response, revision, candidate_id, text_version):
    """Ignore extra output and accept only one matching tool proposal."""
    if (not isinstance(response, dict) or response.get('status') != 'completed' or
            not isinstance(response.get('output'), list) or len(response['output']) > 32):
        raise ValueError('private audio review incomplete')
    calls = [item for item in response['output'] if isinstance(item, dict) and item.get('type') == 'function_call']
    if len(calls) != 1 or calls[0].get('name') != 'review_private_audio_segment' or not isinstance(calls[0].get('arguments'), str):
        raise ValueError('private audio review has no unique proposal')
    try:
        args = json.loads(calls[0]['arguments'])
        if (not isinstance(args, dict) or set(args) != {'revision', 'candidate_id', 'text_version', 'action'} or
                type(args['revision']) is not int or args['revision'] != revision or
                type(args['candidate_id']) is not int or args['candidate_id'] != candidate_id or
                args['text_version'] != text_version or args['action'] not in {'allow', 'discard'}):
            raise ValueError('invalid private audio proposal')
    except (ValueError, TypeError, UnicodeError):
        raise ValueError('invalid private audio proposal') from None
    return args['action']


class PrivateResponsesUsage:
    """Bounded in-memory journal for a separately admitted Responses budget.

    It must be included in the existing durable trial receipt before the
    runner releases its budget reservation. Sealing does not assume that
    in-flight requests were cancelled or free.
    """
    def __init__(self, max_calls):
        if type(max_calls) is not int or not 1 <= max_calls <= 64:
            raise ValueError('invalid private Responses call bound')
        self._max_calls = max_calls
        self._lock = threading.Lock()
        self._attempts = {}
        self._sealed = False

    def reserve(self):
        with self._lock:
            if self._sealed or len(self._attempts) >= self._max_calls:
                raise ValueError('private Responses budget unavailable')
            token = uuid.uuid4().hex
            self._attempts[token] = None
            return token

    def settle(self, token, usage):
        with self._lock:
            if token not in self._attempts or self._attempts[token] is not None:
                raise ValueError('unknown private Responses lease')
            # Empty records are deliberately treated as unknown by the
            # existing budget sanitizer, including timeout and malformed use.
            self._attempts[token] = copy.deepcopy(usage) if isinstance(usage, dict) else {}

    def snapshot(self, *, seal=False):
        with self._lock:
            if seal:
                self._sealed = True
            return [copy.deepcopy(value) if value is not None else {} for value in self._attempts.values()]


class PrivateResponsesTransport:
    """Single-attempt Responses transport; an external budget lease is mandatory.

    This is not an admission or a capability switch. The paid runner provides
    a ledger-backed lease before a request can construct an HTTPS connection.
    No prompt, provider error body, credential or exception text is logged.
    """
    MAX_RESPONSE_BYTES = 262144

    def __init__(self, api_key, *, reserve, settle, timeout=10, managed_stop=None):
        if (not isinstance(api_key, str) or not api_key or
                any(not 33 <= ord(c) <= 126 for c in api_key) or
                not callable(reserve) or not callable(settle) or
                isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or
                not math.isfinite(timeout) or not 0 < timeout <= 30):
            raise ValueError('invalid private Responses transport')
        self._api_key = api_key
        self._reserve = reserve
        self._settle = settle
        self._timeout = timeout
        self._managed_stop = managed_stop

    def __call__(self, request):
        if (not isinstance(request, dict) or request.get('model') != 'gpt-6-luna' or
                request.get('store') is not False or request.get('max_output_tokens') != OUTPUT_TOKENS):
            raise ValueError('invalid private Responses request')
        try:
            payload = json.dumps(request, ensure_ascii=False, allow_nan=False).encode('utf-8')
        except (TypeError, ValueError, UnicodeError):
            raise ValueError('invalid private Responses request') from None
        if len(payload) > PRIVATE_RESPONSE_INPUT_BYTES:
            raise ValueError('private Responses request too large')
        # Reserve before constructing a connection. A timed-out or cancelled
        # call may still be billable, so never return its lease as unused.
        connection, lease, result, usage = None, None, None, None
        try:
            def start_request():
                nonlocal connection, lease
                lease = self._reserve()
                connection = http.client.HTTPSConnection('api.openai.com', timeout=self._timeout)
                connection.request('POST', '/v1/responses', body=payload, headers={
                    'Authorization': 'Bearer ' + self._api_key, 'Content-Type': 'application/json',
                    'Accept': 'application/json'})
            # A threshold observation and the actual request initiation use the
            # same lock. A previously started request remains uncertain.
            if self._managed_stop is None:
                start_request()
            else:
                self._managed_stop.start_if_open(start_request)
            response = connection.getresponse()
            raw = response.read(self.MAX_RESPONSE_BYTES + 1)
            if response.status != 200 or len(raw) > self.MAX_RESPONSE_BYTES:
                raise ValueError('private Responses failed')
            result = json.loads(raw)
            if not isinstance(result, dict):
                raise ValueError('private Responses failed')
            response_id, observed = result.get('id'), result.get('usage')
            if (not isinstance(response_id, str) or not 1 <= len(response_id) <= 512 or
                    not isinstance(observed, dict)):
                raise ValueError('private Responses usage unavailable')
            usage = {'response_id': response_id, 'usage': copy.deepcopy(observed)}
        except Exception:
            result = None
        finally:
            if connection is not None:
                try:
                    connection.close()
                except Exception:
                    pass
            # None means remote usage is unknown, not zero. The accounting
            # owner must preserve that marker even when the call was retired.
            if lease is not None:
                try:
                    self._settle(lease, usage)
                except Exception:
                    result = None
        if lease is None:
            raise ValueError('private Responses admission unavailable') from None
        if result is None:
            raise RuntimeError('private Responses failed or usage unconfirmed') from None
        return result


PENDING_RECEPTION_SECONDS = 1.0
PENDING_RECEPTION_LIMIT = 16

# A wire payload cannot manufacture this local identity. Ordinary RuntimeError
# from callbacks or transport processing must not be mistaken for a protocol
# branch merely because it has a similar message.
_RECEIVE_BRANCH_MARKER = object()


def live_receive_error(branch, message, server_code='not_applicable', client_command='not_applicable',
                       *, client_reference=None, response_reference=None, continuation_context=None,
                       server_error=None):
    error = RuntimeError(message)
    error._denwamate_branch_marker = _RECEIVE_BRANCH_MARKER
    error._denwamate_branch = branch
    error._denwamate_server_code = server_code
    error._denwamate_client_command = client_command
    error._denwamate_client_reference = client_reference
    error._denwamate_response_reference = response_reference
    error._denwamate_continuation_context = continuation_context
    error._denwamate_server_error = server_error
    return error


# A Live error event's own type and code, and its message only as ASCII text
# with quoted values, provider IDs and anything with digits replaced. Messages
# with other non-ASCII text (caller speech, names) are not kept at all.
_ERROR_TOKEN = re.compile(r'[a-z][a-z0-9_.]{0,63}')
_MESSAGE_ID = re.compile(r"\b(?:[A-Za-z]+[_-])+[A-Za-z0-9]{6,}\b|\b[A-Za-z0-9]{20,}\b|\b\w*\d\w*\b")
_MESSAGE_QUOTED = re.compile(r"'[^']*'|\"[^\"]*\"|`[^`]*`")
LIVE_ERROR_MESSAGE_LIMIT = 200


def safe_server_error(detail):
    def token(value):
        return value if type(value) is str and _ERROR_TOKEN.fullmatch(value) else None
    message = detail.get('message') if isinstance(detail, dict) else None
    message = message if type(message) is str and 0 < len(message) <= 1000 else None
    if message is not None:
        message = _MESSAGE_QUOTED.sub('[value]', message)
    if (type(message) is not str or not message or not message.isascii() or
            any(not (ch.isprintable() or ch == ' ') for ch in message)):
        message = None
    else:
        message = _MESSAGE_ID.sub('[id]', message)
        message = ' '.join(message.split())[:LIVE_ERROR_MESSAGE_LIMIT] or None
    return {'type': token(detail.get('type')) if isinstance(detail, dict) else None,
            'code': token(detail.get('code')) if isinstance(detail, dict) else None,
            'message': message}


# What a Live error event does to the call. Only an unusable account or key
# stops the reception (a new connection would fail the same way); an ended or
# expired session is replaced once by a new connection (LiveMediaPeer). Every
# other error, answered command or not, is recorded and the call goes on: on
# the 12/07 15:41 call an uncorrelated invalid_request_error "Responses handoff
# incomplete." (the caller spoke while a backend response was still running)
# ended an answered call that could have continued.
LIVE_STOP_ERROR_TYPES = frozenset({'authentication_error', 'permission_error'})
LIVE_STOP_ERROR_CODES = frozenset({'insufficient_quota', 'invalid_api_key'})
LIVE_RECONNECT_ERROR_CODES = frozenset({'session_expired', 'session_closed', 'session_not_found'})
LIVE_FATAL_ERROR_TYPES = LIVE_STOP_ERROR_TYPES
LIVE_FATAL_ERROR_CODES = LIVE_STOP_ERROR_CODES | LIVE_RECONNECT_ERROR_CODES
LIVE_RECOVERED_ERRORS_LIMIT = 8
# A session that keeps failing is replaced rather than skipped forever.
LIVE_SKIPPED_ERRORS_LIMIT = 32


def live_error_disposition(info):
    """'stop', 'reconnect' or 'continue' for a safe_server_error() result."""
    if info.get('type') in LIVE_STOP_ERROR_TYPES or info.get('code') in LIVE_STOP_ERROR_CODES:
        return 'stop'
    if info.get('code') in LIVE_RECONNECT_ERROR_CODES:
        return 'reconnect'
    return 'continue'
# A sent continuation is outstanding until the backend starts its response.
CONTINUATION_SETTLE_SECONDS = 10.0


def reception_instructions(pc_fixed, live_greeting):
    """Reception rules shared by every voice provider."""
    if pc_fixed:
        return PC_RECEPTION_INSTRUCTIONS.split("。", 1)[1] if live_greeting else PC_RECEPTION_INSTRUCTIONS
    return LIVE_RECEPTION_INSTRUCTIONS if live_greeting else RECEPTION_INSTRUCTIONS


def reception_tool_for(pc_fixed):
    """record_reception_update; the PC reception adds an explicit finish."""
    if not pc_fixed:
        return RECEPTION_TOOL
    reception_tool = copy.deepcopy(RECEPTION_TOOL)
    operation = reception_tool["parameters"]["properties"]["operation"]
    operation["enum"].append("finish")
    operation["description"] = operation["description"].replace(
        "最新発話の全項目の必要更新を適用した後、最後にreviewを呼ぶ。",
        "必要な更新を適用したらreviewで整理する。reviewだけでは締めない。相手の依頼への応答を終え、"
        "会話の流れから締めに進めると判断した場合だけ別にfinishを呼ぶ。finishのvalueは空、evidenceは直近の発信者発話の最後の断片から引用し、"
        "context_versionは直前の結果の版を指定する。")
    reception_tool["parameters"]["properties"]["context_version"]["description"] += (
        "finishにも直前のtool結果の現行版が必要。")
    return reception_tool


def reception_policy(pc_fixed):
    """How the model judging reception uses the tool, without the reception rules."""
    return ("会話全体と現在の受付情報を意味で理解してrecord_reception_updateを使う。valueは原文の抜き出しや定型文への一致ではなく、要約・補足・訂正・何への肯定/辞退かを判断する。evidenceは発信者の原文を文字どおり引用する。照合できない値はAI候補・発信者未確認であり、確認済みや正確な原文対応と断言しない。発信者の実際の根拠を使い、根拠なしでは提案しない。未撤回の条件を落とさず、雑談は業務要約に混ぜない。根拠のない氏名/番号や確認済み状態を作らない。返却されたrevisionと状態を使う。"
            + ("最新発話の必要な更新後にreviewで整理する。reviewは締めの指示ではない。未回答の依頼や話の続きがなく、締めに進めると判断したときだけ別にfinishを使う。" if pc_fixed else "最新発話に必要な全項目の更新を適用し終えたら最後にoperation=reviewで全体を整理済みと伝える。")
            + "途中の単一項目の成功を全体完了とみなさない。"
            + ("review後も確認待ちはそのままとし、reception_completeは締め準備であって保存成功や音声完了ではない。" if pc_fixed else "review後も確認待ちはそのまま扱い、reception_completeと保存成功を確認する。保存結果前に受付完了を断言しない。"))


class SentLiveCommands:
    """Bounded, connection-local event correlation; never retain wire IDs/text.

    Control IDs are retained without eviction until the fixed table is full,
    so a reused ID is permanently ambiguous. Locally generated audio IDs live
    in a separate rolling table because audio packets are frequent. Only keyed
    fingerprints and fixed command kinds are kept, never the IDs themselves.
    """
    CONTROL_LIMIT = 256
    AUDIO_LIMIT = 1024
    GENERATED_PREFIX = 'denwamate_auto_'

    def __init__(self):
        self._key = uuid.uuid4().bytes
        self._lock = threading.Lock()
        self._control = {}
        self._audio = OrderedDict()

    def _digest(self, event_id):
        if type(event_id) is not str or not event_id or len(event_id) > 512:
            return None
        return hashlib.blake2s(event_id.encode('utf-8', 'surrogatepass'),
                               key=self._key, digest_size=16).digest()

    def record(self, event_id, command, *, generated=False, continuation_context=None):
        digest = self._digest(event_id)
        if digest is None or type(command) is not str or command not in md.LIVE_CLIENT_COMMANDS:
            return None
        context = (copy.deepcopy(continuation_context) if command == 'response.create' and
                   md.valid_continuation_context(continuation_context) else None)
        with self._lock:
            # A caller-supplied ID must not impersonate our generated namespace.
            if not generated and event_id.startswith(self.GENERATED_PREFIX):
                for table in (self._control, self._audio):
                    if digest in table:
                        table[digest] = None
                return None
            audio = generated and command == 'session.input_audio.append'
            table = self._audio if audio else self._control
            for existing in (self._control, self._audio):
                if digest in existing:
                    existing[digest] = None  # duplicate is not attributable
                    return None
            if audio:
                if len(table) >= self.AUDIO_LIMIT:
                    table.popitem(last=False)
                table[digest] = (command, context)
            elif len(table) < self.CONTROL_LIMIT:
                table[digest] = (command, context)
            else:
                return None
        return (audio, digest)

    def failed(self, token):
        if token is not None:
            audio, digest = token
            with self._lock:
                table = self._audio if audio else self._control
                if digest in table:
                    table[digest] = None

    def correlate_detail(self, nested, outer=None):
        # The nested error.client_event_id identifies the rejected command.
        # A contradictory outer client_event_id makes the association unsafe.
        if nested is None:
            return 'unknown', 'missing', None
        digest = self._digest(nested)
        if digest is None:
            return 'unknown', 'invalid', None
        if outer is not None and (type(outer) is not str or outer != nested):
            return 'unknown', 'conflicting', None
        with self._lock:
            for table in (self._control, self._audio):
                if digest in table:
                    entry = table[digest]
                    if entry is None:
                        return 'unknown', 'ambiguous', None
                    command, context = entry
                    return command, 'matched', copy.deepcopy(context)
            # This includes unsent IDs, a full control table and evicted audio.
            return 'unknown', 'untracked', None

    def correlate(self, nested, outer=None):
        return self.correlate_detail(nested, outer)[:2]

    def command(self, nested, outer=None):
        return self.correlate(nested, outer)[0]

# Counts are local observations, not acknowledgements from Live or Responses.
DELEGATION_COUNT_LIMIT = 65535
DELEGATION_COUNTS = ("delegation_created", "duplicate_delegation", "response_events", "response_created",
    "response_completed", "function_call_completed", "duplicate_function_call", "pending_created",
    "evidence_matched", "rust_accepted", "rust_rejected", "rust_result_unknown", "proposal_applied",
    "proposal_rejected", "receipt_sent", "receipt_send_failed", "continuation_sent", "continuation_send_failed")
REJECTION_CLASSES = ("revision", "evidence_missing", "evidence_ambiguous", "evidence_rejected",
    "confirmation_evidence", "retired", "invalid_arguments", "unknown_function", "capacity",
    "ambiguous_delegation", "not_connected", "other")
PENDING_CLASSES = ("evidence_wait", "caller_settling", "audio_wait", "other")
PENDING_REASONS = {"caller evidence not yet retained": "evidence_wait",
                   "caller material not yet available": "evidence_wait",
                   "caller reply still settling": "caller_settling",
                   "output interval not yet confirmed": "audio_wait"}
REJECTION_REASONS = {"caller evidence timeout": "evidence_missing", "caller evidence ambiguous": "evidence_ambiguous",
    "AI segment retired": "retired", "invalid arguments": "invalid_arguments", "unknown function": "unknown_function",
    "pending capacity exceeded": "capacity", "ambiguous delegation": "ambiguous_delegation",
    "reception not connected": "not_connected"}
REJECTION_RESULTS = {"error:revision": "revision", "error:evidence": "evidence_rejected",
    "error:evidence-order": "evidence_rejected", "error:purpose-context": "evidence_rejected",
    "error:confirmation-evidence": "confirmation_evidence",
    "error:frozen": "retired", "error:tool-capacity": "capacity"}

STARTUP_STAGES = ("connect_attempt", "ws_established", "session_start_sent", "session_started")
STARTUP_FAILURES = frozenset(("timeout", "dns", "tls", "connection_refused", "http_rejected",
                              "session_rejected", "thread_start", "sideband_unavailable",
                              "primary_start_timeout", "sideband_start_timeout", "unknown"))


def observed_responses_reached(status, limit):
    """Use observed created/completed counters as a stop request, not a server cap."""
    observation = status.get('delegation_observation') or {}
    counts = observation.get('counts') or {}
    if observation.get('availability') != 'observed' or not isinstance(counts, dict):
        return False
    return any(type(value) is int and value >= limit for value in
               (counts.get('response_created'), counts.get('response_completed')))


def startup_failure(error):
    """Classify by exception type only; never stringify exceptions or responses."""
    if isinstance(error, TimeoutError):
        return "timeout", None
    if isinstance(error, socket.gaierror):
        return "dns", None
    if isinstance(error, ssl.SSLError):
        return "tls", None
    if isinstance(error, ConnectionRefusedError):
        return "connection_refused", None
    if isinstance(error, InvalidStatus):
        try:
            status = error.response.status_code
        except Exception:
            status = None
        return "http_rejected", status if type(status) is int and 100 <= status <= 599 else None
    return "unknown", None


def clean_startup_diagnostic(value):
    """Detach and validate the fixed public shape, including untrusted callers."""
    if type(value) is not dict:
        return None
    stage, failure, status = value.get("stage"), value.get("failure"), value.get("http_status")
    stage = stage if type(stage) is str and stage in STARTUP_STAGES else None
    failure = failure if type(failure) is str and failure in STARTUP_FAILURES else None
    status = status if failure == "http_rejected" and type(status) is int and 100 <= status <= 599 else None
    raw_times = value.get("elapsed_seconds")
    times = {}
    previous = None
    for index, name in enumerate(STARTUP_STAGES):
        item = raw_times.get(name) if type(raw_times) is dict else None
        try:
            valid = (stage is not None and index <= STARTUP_STAGES.index(stage) and
                     type(item) in (int, float) and math.isfinite(item) and 0 <= item <= 86400 and
                     (previous is None or item >= previous))
        except OverflowError:
            valid = False
        times[name] = round(item, 3) if valid else None
        if valid:
            previous = item
    result = {"stage": stage, "failure": failure, "http_status": status, "elapsed_seconds": times}
    sideband = value.get('sideband')
    if type(sideband) is dict:
        phase = sideband.get('phase')
        phase = phase if phase in ('connecting', 'connected', 'failed', 'retired') else None
        category = sideband.get('category')
        category = category if phase == 'failed' and type(category) is str and category in STARTUP_FAILURES | {'closed'} else None
        http = sideband.get('http_status')
        http = http if category == 'http_rejected' and type(http) is int and 100 <= http <= 599 else None
        close = sideband.get('close_code')
        close = close if category == 'closed' and type(close) is int and 1000 <= close <= 4999 else None
        def duration(key):
            item = sideband.get(key)
            try:
                return round(item, 3) if type(item) in (int, float) and math.isfinite(item) and 0 <= item <= 86400 else None
            except OverflowError:
                return None
        if phase is not None:
            result['sideband'] = {'phase': phase, 'category': category, 'http_status': http,
                                  'close_code': close, 'started_seconds': duration('started_seconds'),
                                  'duration_seconds': duration('duration_seconds')}
    return result


class ManagedResponseStop:
    """Per-session local created-ID observation, never a provider billing cap."""
    def __init__(self, limit, stop_event):
        if type(limit) is not int or limit != 10:
            raise ValueError('invalid managed observation stop')
        self.limit, self.stop_event = limit, stop_event
        self.lock = threading.RLock()
        self.ids = set()
        self.requested = False
        self.failed = False
        self.on_stop = None

    def observe(self, envelope):
        nested = envelope.get('event') if isinstance(envelope, dict) else None
        if not isinstance(nested, dict) or nested.get('type') != 'response.created':
            return
        response = nested.get('response')
        ident = response.get('id') if isinstance(response, dict) else None
        try:
            valid = isinstance(ident, str) and 1 <= len(ident) <= 512
            digest = hashlib.sha256(ident.encode('utf-8')).digest() if valid else None
        except UnicodeError:
            digest = None
        with self.lock:
            was_stopped = self.stop_event.is_set()
            if digest is None or (digest not in self.ids and len(self.ids) >= 1000):
                self.failed = True
                self.stop_event.set()
            else:
                self.ids.add(digest)
                if len(self.ids) >= self.limit:
                    self.requested = True
                    self.stop_event.set()
            notify = not was_stopped and self.stop_event.is_set()
        if notify:
            self._notify_stop()

    def start_if_open(self, operation):
        with self.lock:
            if self.stop_event.is_set():
                raise ValueError('managed observation stop requested')
            return operation()

    def fail(self):
        with self.lock:
            notify = not self.stop_event.is_set()
            self.failed = True
            self.stop_event.set()
        if notify:
            self._notify_stop()

    def _notify_stop(self):
        if self.on_stop is not None:
            try:
                self.on_stop()
            except Exception:
                # The event remains set and the runner's cleanup still owns
                # gating and finalization; this is not a successful close.
                pass


class StartupDiagnostics:
    """Per-attempt observations; clocks are offsets, not wall times or payloads."""
    def __init__(self):
        self.lock = threading.Lock()
        self.origin = None
        self.stage = None
        self.failure = None
        self.http_status = None
        self.times = {}
        self.sideband = None
        self.sideband_started = None

    def sideband_begin(self):
        with self.lock:
            if self.sideband is None:
                now = time.monotonic()
                self.sideband_started = now
                self.sideband = {'phase': 'connecting', 'category': None, 'http_status': None,
                                 'close_code': None, 'started_seconds': now - self.origin if self.origin is not None else None,
                                 'duration_seconds': None}

    def sideband_end(self, error=None):
        with self.lock:
            if self.sideband is None or self.sideband['phase'] != 'connecting':
                return
            self.sideband['duration_seconds'] = time.monotonic() - self.sideband_started
            if error is None:
                self.sideband['phase'] = 'connected'
                return
            safe = getattr(error, '_sideband_failure', None)
            if not isinstance(safe, tuple) or len(safe) != 3:
                safe = ('unknown', None, None)
            self.sideband.update(phase='failed', category=safe[0], http_status=safe[1], close_code=safe[2])

    def sideband_retire(self):
        with self.lock:
            if self.sideband is not None and self.sideband['phase'] == 'connecting':
                self.sideband['duration_seconds'] = time.monotonic() - self.sideband_started
                self.sideband['phase'] = 'retired'

    def mark(self, stage):
        if stage not in STARTUP_STAGES:
            return
        with self.lock:
            # Do not infer a preceding stage or overwrite a later observation.
            if stage != "connect_attempt" and self.stage is None:
                return
            if self.stage is not None and STARTUP_STAGES.index(stage) <= STARTUP_STAGES.index(self.stage):
                return
            self.stage = stage
            try:
                now = time.monotonic()
                if type(now) not in (int, float) or not math.isfinite(now):
                    return
                if stage == "connect_attempt":
                    self.origin = now
                elapsed = now - self.origin if self.origin is not None else None
                if (type(elapsed) in (int, float) and math.isfinite(elapsed) and 0 <= elapsed <= 86400 and
                        all(previous is None or elapsed >= previous for previous in self.times.values())):
                    self.times[stage] = elapsed
            except Exception:
                pass

    def fail(self, error=None, *, code=None):
        failure, status = startup_failure(error) if code is None else (code, None)
        with self.lock:
            if self.failure is None:
                self.failure = failure if failure in STARTUP_FAILURES else "unknown"
                self.http_status = status

    def snapshot(self):
        with self.lock:
            return clean_startup_diagnostic({"stage": self.stage, "failure": self.failure,
                                             "http_status": self.http_status, "elapsed_seconds": dict(self.times),
                                             "sideband": dict(self.sideband) if self.sideband else None})


class Transport(Protocol):
    def send(self, message: str): ...
    def recv(self, timeout: float): ...
    def close(self): ...


class _ReceivePollTimeout(TimeoutError):
    """Only an idle transport recv, never a timeout while processing its event."""


@dataclass
class VoiceEvent:
    kind: str
    audio: bytes = b""
    text: str = ""
    start_ms: int | None = None
    end_ms: int | None = None
    segment: str = "ai"
    client_event_id: str | None = None
    arrival_sequence: int | None = None
    received_after_gate: bool | None = None


class VoiceAI(Protocol):
    def start(self): ...
    def append_audio(self, pcm: bytes): ...
    def receive(self, timeout: float = 2) -> VoiceEvent: ...
    def stop_audio(self): ...
    def close(self, timeout: float = 2) -> bool: ...


def encode_ulaw(pcm):
    if len(pcm) % 2:
        raise ValueError("PCM requires complete 16-bit samples")
    out = bytearray()
    for (sample,) in struct.iter_unpack("<h", pcm):
        value = min(abs(sample), 32635) + 132
        exponent = max(0, min(7, value.bit_length() - 8))
        code = (0x80 if sample < 0 else 0) | exponent << 4 | ((value >> (exponent + 3)) & 15)
        out.append((~code) & 255)
    return bytes(out)


def decode_ulaw(data):
    result = bytearray()
    for byte in data:
        code = (~byte) & 255
        value = ((((code & 15) << 3) + 132) << ((code >> 4) & 7)) - 132
        result.extend(struct.pack("<h", -value if code & 128 else value))
    return bytes(result)


class MockVoiceAI:
    """Synthetic tone or fixed speech clip; never recognition or understanding."""
    def __init__(self, fixture=None):
        self.active = False
        self.position = 0
        self.pending = b""
        self.clip = None
        if fixture is not None:
            from speech_media import ClipCycle
            self.clip = ClipCycle(fixture)

    def start(self):
        self.active = True

    def append_audio(self, pcm):
        if len(pcm) % 2:
            raise ValueError("partial PCM sample")
        if self.active:
            count = len(pcm) // 2
            samples = self.clip.take(count) if self.clip else [
                round(9000 * math.sin(2 * math.pi * 660 * (self.position + i) / 8000))
                for i in range(count)]
            self.pending = struct.pack("<" + "h" * count, *samples)
            self.position += count

    def receive(self, timeout=2):
        audio, self.pending = self.pending, b""
        return VoiceEvent("audio", audio=audio)

    def stop_audio(self):
        self.active = False
        self.pending = b""

    def close(self, timeout=2):
        self.stop_audio()
        return True


class OpenAILiveAdapter:
    """Stateful GPT-Live adapter, using PCMU/8k wire audio, PCM16/8k locally.

    There is no key lookup, retry, or UI setting to enable billing. The prepared
    real-network connector is programmatic, explicit and disabled by default;
    a future runner must obtain actual permission, budget and stop conditions.
    """
    def __init__(self, transport: Transport):
        self.transport = transport
        self.startup_diagnostic = StartupDiagnostics()
        self.state = "new"
        self.audio_enabled = False
        self.session_id = None
        self.usage_seconds = None
        self.finalized = False
        # Local PoC identity, not a provider turn/fragment ID or DB record.
        self.ai_segment_id = str(uuid.uuid4())
        self.transcripts = deque(maxlen=100)
        # Separate from the raw arrival ring once the AI audio gate closes.
        self._frozen_transcripts = None
        self.transcript_count = 0
        self.transcript_after_gate_count = 0
        self.transcript_revision = 0
        self._transcript_lock = threading.Lock()
        self._audio_gated = False
        self._diagnostic_pcmu = None
        self._diagnostic_pcm = None
        self.delegation_mode = "client"
        self.reception_fragment = None
        self.reception_proposal = None
        self.reception_complete_hook = None
        self.private_proxy_proposal = None
        self.private_proxy_enabled = False
        self.review_private_proposals = False
        # Audio review of reflected Live output; off on the normal entries.
        self.review_private_audio = False
        self._timing = deque(maxlen=4000)
        self._timing_started = time.monotonic()
        self._timing_audio_at = None
        self.private_output_pending = False
        # Installed only by a separately admitted application-side Responses
        # capability. The ordinary Live connector does not provide one.
        self.private_response_create = None
        self._private_response_create = None
        # Captured together with private_proxy_enabled at call creation.
        # Installing a factory after start cannot change this call's route.
        self.private_reflection_connect = None
        self._private_reflection_connect = None
        # Local successful tool-output delivery, not provider/model read proof.
        self._reception_context_delivered = None
        self.transcript_observer = None
        self.transcript_archive = None
        self.delegations = {}
        self.tool_calls = {}
        self.backend_usage = []
        self._backend_usage_unknown = False
        self.delegation_diagnostics = deque(maxlen=100)
        self.reception_audit = deque(maxlen=512)
        # Only the incoming runner's captured opt-in can install this observer.
        # Its records contain references, never raw backend arguments.
        self.reception_diagnostics = deque(maxlen=512)
        self.reception_diagnostic_observer = None
        self._pending_lock = threading.RLock()
        self._pending_reception = {}
        self._close_lock = threading.Lock()
        self._observation_lock = threading.Lock()
        self._observation_started = False
        self._observation_counts = dict.fromkeys(DELEGATION_COUNTS, 0)
        self._observation_rejections = dict.fromkeys(REJECTION_CLASSES, 0)
        self._observation_pending_reasons = dict.fromkeys(PENDING_CLASSES, 0)
        self._observation_saturated = False
        self._sent_commands = SentLiveCommands()
        # Installed before start by the admitted runner, never via later UI edits.
        self.managed_response_stop = None
        self._managed_response_stop = None
        self._processed_managed_created = {}
        # Live errors the call survived (rejected backend continuations), with
        # their safe type/code/message, for the media diagnostic.
        self.live_errors = []
        self._live_error_count = 0
        self._answered_untracked = set()
        # (delegation ID, monotonic deadline) of a sent backend continuation that
        # has not yet started a response; no other response.create meanwhile.
        self._continuation_outstanding = None

    def _note_live_error(self, branch, command, info):
        """Record an error the call goes on after; a session that keeps failing is replaced."""
        self._live_error_count += 1
        if len(self.live_errors) < LIVE_RECOVERED_ERRORS_LIMIT:
            self.live_errors.append({**md.clock(), 'branch': branch,
                                     'client_command': command if command in md.LIVE_CLIENT_COMMANDS else 'unknown',
                                     'type': info.get('type'), 'code': info.get('code'), 'message': info.get('message')})
        if self._live_error_count > LIVE_SKIPPED_ERRORS_LIMIT:
            error = live_receive_error(branch if branch in md.LIVE_RECEIVE_BRANCHES else 'unknown',
                                       'Live errors kept recurring')
            error._denwamate_disposition = 'reconnect'
            raise error

    def _observe(self, name, *, rejection=False):
        # Only locally selected keys are accepted; never retain a wire value.
        with self._observation_lock:
            counts = self._observation_rejections if rejection else self._observation_counts
            if name not in counts:
                return
            if counts[name] < DELEGATION_COUNT_LIMIT:
                counts[name] += 1
            else:
                self._observation_saturated = True

    def _observe_pending(self, reason):
        # Keep only a fixed class; the original reason is never retained.
        category = PENDING_REASONS.get(reason, "other") if isinstance(reason, str) else "other"
        with self._observation_lock:
            for counts, key in ((self._observation_counts, "pending_created"),
                                (self._observation_pending_reasons, category)):
                if counts[key] < DELEGATION_COUNT_LIMIT:
                    counts[key] += 1
                else:
                    self._observation_saturated = True

    def observe_rust_result(self, reply):
        """Record only the outcome of an actual RAPPLYS, not its payload."""
        if isinstance(reply, str) and reply.startswith("applied:"):
            self._observe("rust_accepted")
        elif isinstance(reply, str) and reply.startswith("error:"):
            self._observe("rust_rejected")
        else:
            self._observe("rust_result_unknown")

    def delegation_observation(self):
        """Detached, bounded per-session counts; absent observations are not zeros."""
        with self._observation_lock:
            if not self._observation_started:
                return {"availability": "not_observed", "counts": None, "rejections": None, "stages": None}
            if self.delegation_mode != "responses":
                return {"availability": "not_applicable", "counts": None, "rejections": None, "stages": None}
            counts, rejects = dict(self._observation_counts), dict(self._observation_rejections)
            pending_reasons = dict(self._observation_pending_reasons)
            def stage(observed, upstream):
                return "observed" if observed else ("not_observed" if upstream else "not_reached")
            evidence = (counts["evidence_matched"] or counts["pending_created"] or
                        rejects["evidence_missing"] or rejects["evidence_ambiguous"])
            rust = counts["rust_accepted"] + counts["rust_rejected"]
            stages = {"delegation": "observed" if counts["delegation_created"] else "not_observed",
                "responses": stage(counts["response_events"], counts["delegation_created"]),
                "function_call": stage(counts["function_call_completed"], counts["response_events"]),
                "evidence": stage(evidence, counts["function_call_completed"]),
                "rust": ("observed" if rust else "unknown" if counts["rust_result_unknown"] else
                         "not_observed" if counts["evidence_matched"] else "not_reached"),
                "receipt": stage(counts["receipt_sent"] + counts["receipt_send_failed"], counts["function_call_completed"]),
                "continuation": stage(counts["continuation_sent"] + counts["continuation_send_failed"], counts["response_completed"])}
            return {"availability": "observed", "counts": counts, "rejections": rejects,
                    "pending_reasons": pending_reasons, "stages": stages,
                    "count_limit": DELEGATION_COUNT_LIMIT, "saturated": self._observation_saturated}

    def transcript_snapshot(self):
        """Detached bounded fragments in arrival order; times are session-relative.

        received_after_gate is only the local receive/gate observation. It says
        nothing about a human turn, generation time or audible playback.
        """
        return self.transcript_view()["fragments"]

    def transcript_view(self):
        """Detached window and counters captured under the same lock."""
        return self._transcript_view(visible=False)

    def visible_transcript_view(self):
        """Bounded AI-segment display, frozen independently of later arrivals."""
        return self._transcript_view(visible=True)

    def _transcript_view(self, *, visible):
        with self._transcript_lock:
            events = self._frozen_transcripts if visible and self._frozen_transcripts is not None else self.transcripts
            fragments = [{"speaker": "caller" if event.kind == "caller_text" else "assistant",
                          "text": event.text, "start_ms": event.start_ms, "end_ms": event.end_ms,
                          "arrival_sequence": event.arrival_sequence,
                          "received_after_gate": event.received_after_gate, "segment": event.segment,
                          "ai_segment_id": self.ai_segment_id, "live_session_id": self.session_id}
                         for event in events]
            return {"fragments": copy.deepcopy(fragments), "received_count": self.transcript_count,
                    "late_count": self.transcript_after_gate_count, "revision": self.transcript_revision,
                    "capacity": self.transcripts.maxlen}

    def clear_transcripts(self):
        """Forget this window without recycling fragment identities."""
        with self._transcript_lock:
            self.transcripts.clear()
            if self._frozen_transcripts is not None:
                self._frozen_transcripts.clear()
            self.transcript_revision += 1

    def _store_transcript_locked(self, item):
        self.transcript_count += 1
        item.arrival_sequence = self.transcript_count
        if item.received_after_gate:
            self.transcript_after_gate_count += 1
        self.transcripts.append(item)
        # Enqueue under the sequence lock so primary and reflected fragments
        # cannot reach the append-only archive in the opposite order.
        if self.transcript_archive is not None:
            self.transcript_archive.append(self, item)

    def record_written_proxy(self, text, start, end):
        with self._transcript_lock:
            if self.private_output_pending and self.state == 'active' and not self._audio_gated:
                self._store_transcript_locked(VoiceEvent('assistant_text', text=text, start_ms=start,
                                                        end_ms=end, received_after_gate=False))

    @classmethod
    def connect_local(cls, url):
        parsed = urlsplit(url)
        if parsed.scheme != "ws" or parsed.hostname not in {"127.0.0.1", "::1"} or parsed.username or parsed.password or parsed.query:
            raise ValueError("only literal loopback mock WebSocket endpoints are enabled")
        from websockets.sync.client import connect
        return cls(connect(url, proxy=None, open_timeout=2, close_timeout=1, max_size=262144))

    @classmethod
    def connect_authorized(cls, *, api_key=None, allow_network=False, open_timeout=5):
        """Prepare a transport only; don't start a session or infer permission.

        The mock Console/UI never invokes this. Passing True isn't evidence of
        authorization or a billing cap. A separate runner must supply the key
        directly and enforce its agreed run/stop conditions separately.
        Tests replace connect with a fake; this path hasn't contacted OpenAI.
        """
        if allow_network is not True:
            raise PermissionError("real Live connection requires explicit authorization")
        if not isinstance(api_key, str) or not api_key or any(not 33 <= ord(c) <= 126 for c in api_key):
            raise ValueError("an explicit nonempty API key is required")
        import logging
        from websockets.sync.client import connect
        from live_transport import BoundedWebSocketTransport
        # Library DEBUG handshakes can contain Authorization. Don't attach this
        # connection to ambient debug loggers or expose raw handshake failures.
        logger = logging.Logger("denwamate.live.transport", level=logging.WARNING)
        logger.addHandler(logging.NullHandler())
        logger.propagate = False
        connection = None
        transport = None
        diagnostic = StartupDiagnostics()
        diagnostic.mark("connect_attempt")
        try:
            connection = connect("wss://api.openai.com/v1/live/sessions",
                                 additional_headers={"Authorization": "Bearer " + api_key},
                                 ssl=ssl.create_default_context(), proxy=None,
                                 compression=None, open_timeout=open_timeout, close_timeout=1,
                                 max_size=262144, logger=logger)
            diagnostic.mark("ws_established")
            transport = BoundedWebSocketTransport(connection)
            adapter = cls(transport)
            adapter.startup_diagnostic = diagnostic
            return adapter
        except Exception as error:
            diagnostic.fail(error)
            if transport is not None or connection is not None:
                try:
                    (transport if transport is not None else connection).close()
                except Exception:
                    pass
            safe_error = RuntimeError("Live WebSocket connection preparation failed")
            safe_error.startup_diagnostic = diagnostic.snapshot()
            raise safe_error from None

    @staticmethod
    def connect_authorized_sideband(session_id, *, api_key=None, allow_network=False, open_timeout=1.5):
        """Attach once to an existing session; never start one or retry."""
        if allow_network is not True:
            raise PermissionError('sideband requires explicit authorization')
        if (not isinstance(session_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,256}', session_id) or
                not isinstance(api_key, str) or not api_key or any(not 33 <= ord(c) <= 126 for c in api_key)):
            raise ValueError('invalid sideband connection parameters')
        import logging
        from websockets.sync.client import connect
        logger = logging.Logger('denwamate.live.sideband', level=logging.WARNING)
        logger.addHandler(logging.NullHandler())
        logger.propagate = False
        try:
            return connect(f'wss://api.openai.com/v1/live/sessions/{session_id}/attach',
                           additional_headers={'Authorization': 'Bearer ' + api_key},
                           ssl=ssl.create_default_context(), proxy=None, compression=None,
                           open_timeout=open_timeout, close_timeout=1, max_size=262144, logger=logger)
        except Exception as error:
            category, status = startup_failure(error)
            close_code = None
            if isinstance(error, ConnectionClosed):
                category = 'closed'
                close_code = getattr(getattr(error, 'rcvd', None), 'code', None)
            safe_error = RuntimeError('Live sideband connection preparation failed')
            safe_error._sideband_failure = (category, status, close_code)
            raise safe_error from None

    def _timing_note(self, *item):
        timing = getattr(self, '_timing', None)
        if timing is not None:
            timing.append((round(time.monotonic() - self._timing_started, 3),) + item)

    def _timing_event(self, kind, event):
        """Event kinds, nested lifecycle types, error codes and times only."""
        if kind == 'session.output_audio.delta':
            now = time.monotonic()
            if self._timing_audio_at is None or now - self._timing_audio_at > 0.5:
                self._timing_note('audio-start')
            self._timing_audio_at = now
            return
        detail = None
        if kind == 'response.event' and isinstance(event.get('event'), dict):
            nested = event['event']
            detail = str(nested.get('type'))[:64]
            if isinstance(nested.get('item'), dict):
                detail += ':' + str(nested['item'].get('type'))[:32]
        elif kind == 'error' and isinstance(event.get('error'), dict):
            detail = ':'.join(v if isinstance(v, str) and _SAFE_CODE.fullmatch(v) else '?'
                              for v in (event['error'].get('type'), event['error'].get('code')))
        elif kind in ('session.input_transcript.delta', 'session.output_transcript.delta'):
            detail = event.get('start_ms') if type(event.get('start_ms')) is int else None
        self._timing_note('recv', kind if isinstance(kind, str) and _SAFE_CODE.fullmatch(kind) else '?', detail)

    def _write_timing(self):
        if getattr(self, '_timing_written', False) or not getattr(self, '_timing', None):
            return
        self._timing_written = True
        try:
            info = os.stat(TIMING_DIRECTORY)
            if info.st_uid != os.getuid() or info.st_mode & 0o077:
                return
            name = TIMING_DIRECTORY / f"live-{time.strftime('%Y%m%d-%H%M%S')}-{id(self):x}.json"
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'w', encoding='utf-8') as out:
                json.dump(list(self._timing), out)
        except Exception:
            pass

    def send(self, event, *, continuation_context=None):
        kind = event.get('type')
        if kind != 'session.input_audio.append':
            self._timing_note('send', kind if isinstance(kind, str) else '?')
        generated = type(kind) is str and kind in md.LIVE_CLIENT_COMMANDS and 'event_id' not in event
        if generated:
            event = {**event, 'event_id': SentLiveCommands.GENERATED_PREFIX + uuid.uuid4().hex}
        token = self._sent_commands.record(event.get('event_id'), kind, generated=generated,
            continuation_context=continuation_context if self.delegation_mode == 'responses' else None)
        try:
            self.transport.send(json.dumps(event, ensure_ascii=False))
        except Exception:
            self._sent_commands.failed(token)
            raise

    def enable_short_output_capture(self):
        """Opt in before start; bounded to the first eight seconds of Live output."""
        if self.state != "new" or self._diagnostic_pcmu is not None:
            raise ValueError("capture must be selected before session start")
        self._diagnostic_pcmu, self._diagnostic_pcm = bytearray(), bytearray()

    def short_output_capture(self):
        with self._transcript_lock:
            if self._diagnostic_pcmu is None:
                return None
            return bytes(self._diagnostic_pcmu), bytes(self._diagnostic_pcm)

    def start(self, *, model="gpt-live-1", voice="marin", backend_model=None, live_greeting=False, private_proxy_enabled=False):
        starting = self.state == "new"
        try:
            return self._start(model=model, voice=voice, backend_model=backend_model, live_greeting=live_greeting,
                               private_proxy_enabled=private_proxy_enabled)
        except Exception as error:
            if starting:
                self.startup_diagnostic.fail(error)
            raise

    def _start(self, *, model="gpt-live-1", voice="marin", backend_model=None, live_greeting=False, private_proxy_enabled=False):
        if self.state != "new":
            raise RuntimeError("session already started")
        if backend_model is not None and (not isinstance(backend_model, str) or not backend_model.strip()):
            raise ValueError("explicit backend model required for Responses delegation")
        if type(live_greeting) is not bool:
            raise ValueError("explicit greeting mode required")
        if type(private_proxy_enabled) is not bool or (private_proxy_enabled and backend_model is None):
            raise ValueError("private proxy requires a captured Responses mode")
        self.private_proxy_enabled = private_proxy_enabled
        if self.managed_response_stop is not None and (backend_model is None or not private_proxy_enabled):
            raise ValueError('managed observation stop requires captured private Responses')
        self._managed_response_stop = self.managed_response_stop
        self.private_response_model = backend_model
        self._private_response_create = self.private_response_create if private_proxy_enabled else None
        self._private_reflection_connect = self.private_reflection_connect if private_proxy_enabled else None
        self.live_greeting = live_greeting
        pc_fixed = getattr(self, "pc_fixed_reception", False) is True
        reception = reception_instructions(pc_fixed, live_greeting)
        reception_tool = reception_tool_for(pc_fixed)
        delegation = {"type": "client"}
        self.delegation_mode = "client"
        if backend_model is not None:
            self.delegation_mode = "responses"
            delegation = {"type": "responses", "responses": {"model": backend_model,
                "instructions": reception_policy(pc_fixed) + BACKEND_RESULT_POLICY + reception,
                "tools": [reception_tool], "tool_choice": "auto", "parallel_tool_calls": False,
                "max_output_tokens": OUTPUT_TOKENS}}
        session = {
            "model": model, "store": False,
            "instructions": "日本語で短く電話受付をする。" +
                            (PC_CONVERSATION_INSTRUCTIONS if pc_fixed else LIVE_CONVERSATION_INSTRUCTIONS) + reception +
                            (RESPONSES_DELEGATION_POLICY if backend_model is not None else ""),
            "audio": {"format": {"type": "audio/pcmu", "rate": 8000}, "output": {"voice": voice}},
            "delegation": delegation,
        }
        if live_greeting:
            session["input"] = [{"type": "message", "role": "developer",
                                 "content": [{"type": "input_text", "text": LIVE_GREETING}]}]
        self.send({"type": "session.start", "event_id": "denwamate_start", "session": session})
        self.startup_diagnostic.mark("session_start_sent")
        self.state = "starting"

    def configure_private_services(self, key, budget, managed_stop=None, *, allow_sideband=True):
        self.private_response_create = PrivateResponsesTransport(
            key, reserve=budget.reserve, settle=budget.settle, managed_stop=managed_stop)
        if allow_sideband and not callable(self.private_reflection_connect):
            def attach(session_id):
                nonlocal key
                if key is None:
                    raise RuntimeError('sideband already attempted')
                captured, key = key, None
                return self.connect_authorized_sideband(session_id, api_key=captured, allow_network=True)
            self.private_reflection_connect = attach

    def append_instructions(self, content, event_id):
        """Request context repair; neither this send nor its ack proves playback."""
        if self.state != "active" or not isinstance(content, str) or not content.strip() or not isinstance(event_id, str) or not event_id:
            raise ValueError("active session, instruction and event_id required")
        self.send({"type": "session.instructions.append", "event_id": event_id,
                   "delegation_id": None, "content": content})

    def append_audio(self, pcm):
        if (self.state != "active" or not self.audio_enabled or
                (self._managed_response_stop is not None and self._managed_response_stop.stop_event.is_set())):
            return False
        self.send({"type": "session.input_audio.append", "audio": base64.b64encode(encode_ulaw(pcm)).decode("ascii")})
        return True

    def receive(self, timeout=2):
        try:
            return self._receive(timeout)
        except _ReceivePollTimeout:
            # Short receive polls are expected; the startup deadline owns timeout.
            raise
        except Exception as error:
            processing_timeout = isinstance(error, TimeoutError)
            if processing_timeout:
                # Proposal/control and result-send timeouts may follow an
                # applied operation. They are faults, not an idle receive poll.
                error = RuntimeError("Live event processing timed out")
            if self.state == "starting":
                self.startup_diagnostic.fail(error)
            # Snapshot the local state at the exception, before this receiver
            # asks the peer to gate. Locks are sampled separately; another
            # thread can still have gated concurrently. No wire payload is kept.
            marked = getattr(error, '_denwamate_branch_marker', None) is _RECEIVE_BRANCH_MARKER
            branch = error._denwamate_branch if marked else 'unknown'
            server_code = error._denwamate_server_code if marked else 'not_applicable'
            client_command = error._denwamate_client_command if marked else 'not_applicable'
            with self._transcript_lock:
                state = self.state if self.state in md.LIVE_STATES else 'unknown'
                mode = self.delegation_mode if self.delegation_mode in ('client', 'responses') else 'unknown'
                enabled, gated = self.audio_enabled, self._audio_gated
            with self._pending_lock:
                pending = len(self._pending_reception)
            detail = {'branch': branch, 'server_code': server_code, 'client_command': client_command, 'state': state,
                      'delegation_mode': mode, 'audio_enabled': enabled, 'audio_gated': gated,
                      'pending_count': pending}
            if marked and error._denwamate_client_reference is not None:
                detail['client_reference'] = error._denwamate_client_reference
            if marked and error._denwamate_response_reference is not None:
                detail['response_reference'] = error._denwamate_response_reference
            if marked and error._denwamate_continuation_context is not None:
                detail['continuation_context'] = copy.deepcopy(error._denwamate_continuation_context)
            if marked and branch == 'server_error' and getattr(error, '_denwamate_server_error', None) is not None:
                detail['server_error'] = dict(error._denwamate_server_error)
            if md.valid_live_receive(detail):
                try:
                    error._denwamate_receive_diagnostic = detail
                except (AttributeError, TypeError):
                    pass
            if (getattr(error, '_denwamate_disposition', None) is None and state == 'active' and not gated and
                    not isinstance(error, (ConnectionClosed, OSError))):
                # A malformed or unexpected event, a local callback failure or
                # a processing timeout loses that one event, not the call.
                self.delegation_diagnostics.append('Live event skipped (' + branch + ')')
                self._note_live_error(branch, client_command, {})
                return VoiceEvent("control")
            if processing_timeout:
                raise error from None
            raise

    def _receive(self, timeout=2):
        self._retry_pending_reception()
        with self._pending_lock:
            if self._pending_reception:
                deadline = min(item["deadline"] for item in self._pending_reception.values())
                timeout = min(timeout, max(0.001, deadline - time.monotonic()))
        try:
            raw = self.transport.recv(timeout=timeout)
        except TimeoutError:
            self._retry_pending_reception()
            raise _ReceivePollTimeout("Live receive poll timed out") from None
        # The local gate observation and transcript insertion are one atomic
        # operation relative to gate/clear. Otherwise a pre-gate receive can
        # be inserted after the display freeze, or reappear after a clear.
        with self._transcript_lock:
            received_after_gate = self._audio_gated
            event = json.loads(raw)
            if not isinstance(event, dict):
                raise ValueError("Live event must be a JSON object")
            kind = event.get("type")
            self._timing_event(kind, event)
            if kind in {"session.input_transcript.delta", "session.output_transcript.delta"}:
                # Primary output has no binding to released sideband PCM.
                # Keep arrival/count semantics for history without publishing
                # discarded, late or otherwise unverified provider text.
                text = ("［代弁開始後のAI生成文字は非表示］" if
                        kind == "session.output_transcript.delta" and self.private_output_pending else event["delta"])
                item = VoiceEvent("caller_text" if "input_transcript" in kind else "assistant_text",
                                  text=text, start_ms=event["start_ms"], end_ms=event["end_ms"],
                                  received_after_gate=received_after_gate)
                self._store_transcript_locked(item)
        if kind == "error":
            # No full server message or outgoing credentials in diagnostic errors.
            detail = event.get("error", {})
            if not isinstance(detail, dict):
                raise ValueError("Live error must be a JSON object")
            if self.state == "starting":
                self.startup_diagnostic.fail(code="session_rejected")
            code = detail.get('code')
            code = ('missing' if code is None else code if type(code) is str and code in
                    md.LIVE_KNOWN_SERVER_CODES else 'other')
            command, reference, context = self._sent_commands.correlate_detail(
                detail.get('client_event_id'), event.get('client_event_id'))
            info = safe_server_error(detail)
            disposition = live_error_disposition(info)
            if self.state == "active" and disposition == 'continue':
                # Recorded, and the call goes on: a rejected backend continuation
                # (12/07 14:55) ends only that delegated work; an uncorrelated
                # rejection (12/07 15:41 "Responses handoff incomplete.") only
                # the turn the server could not hand to the backend.
                if command == 'response.create' and reference == 'matched' and context is not None:
                    with self._pending_lock:
                        self._continuation_outstanding = None
                self.delegation_diagnostics.append("Live error recorded and skipped (" + code + ")")
                self._note_live_error('server_error', command, info)
                return VoiceEvent("control")
            error = live_receive_error('server_error', 'Live rejected command: ' + code, code, command,
                                       client_reference=reference, continuation_context=context,
                                       server_error=info)
            error._denwamate_disposition = disposition
            raise error
        if kind == "session.started":
            if self.state != "starting":
                raise live_receive_error('unexpected_session_started', 'unexpected session.started')
            session = event["session"]
            if not isinstance(session, dict):
                raise ValueError("Live session must be a JSON object")
            with self._transcript_lock:
                self.session_id = session["id"]
                self.state = "active"
                self.audio_enabled = not self._audio_gated
                if self.live_greeting and self.audio_enabled:
                    # Acknowledgement is not evidence of speech or playback.
                    self.send({"type": "session.commentary.append", "event_id": "greeting_" + uuid.uuid4().hex,
                               "delegation_id": None, "content": LIVE_GREETING})
            with self._observation_lock:
                self._observation_started = True
            self.startup_diagnostic.mark("session_started")
            return VoiceEvent("started")
        if kind == "session.output_audio.delta":
            if self.state == "starting":
                raise live_receive_error('audio_before_started', 'audio before session.started')
            with self._transcript_lock:
                encoded = base64.b64decode(event["delta"], validate=True) if self.audio_enabled else b""
                audio = decode_ulaw(encoded)
                if self._diagnostic_pcmu is not None:
                    count = min(len(encoded), 64000 - len(self._diagnostic_pcmu))
                    self._diagnostic_pcmu.extend(encoded[:count])
                    self._diagnostic_pcm.extend(audio[:count * 2])
            return VoiceEvent("audio", audio=audio)
        if kind in {"session.input_transcript.delta", "session.output_transcript.delta"}:
            if item.kind == "caller_text" and not received_after_gate and self.reception_fragment:
                self.reception_fragment(item.arrival_sequence, item.text)
            if self.transcript_observer and not received_after_gate:
                self.transcript_observer(item)
            self._retry_pending_reception()
            return item
        if kind == "session.delegation.created" and self.delegation_mode == "responses":
            if self.state not in {"active", "closing"}:
                raise live_receive_error('delegation_before_started', 'delegation before session.started')
            delegation = event.get("delegation")
            if isinstance(delegation, dict) and delegation.get("target") == "responses" and isinstance(delegation.get("id"), str):
                self._observe("delegation_created")
                if delegation["id"] in self.delegations:
                    self._observe("duplicate_delegation")
                self.delegations.setdefault(delegation["id"], {"response": None, "calls": 0, "quarantined": False,
                                                                 "pending": set(), "completed": False,
                                                                 "receipts": 0, "receipt_classes": set()})
            else:
                self.delegation_diagnostics.append("invalid delegation")
            return VoiceEvent("control")
        if kind == "response.event" and self.delegation_mode == "responses":
            if self.state not in {"active", "closing"}:
                raise live_receive_error('response_before_started', 'response before session.started')
            self._response_event(event, received_after_gate)
            return VoiceEvent("control")
        if kind == "session.instructions.appended":
            return VoiceEvent("instructions_ack", client_event_id=event.get("client_event_id"),
                              start_ms=event.get("start_ms"), end_ms=event.get("end_ms"))
        if kind in {"session.usage.updated", "session.closed"}:
            usage = event.get("usage", {})
            if not isinstance(usage, dict):
                raise ValueError("Live usage must be a JSON object")
            seconds = usage.get("seconds", self.usage_seconds)
            if seconds is not None:
                try:
                    valid = (not isinstance(seconds, bool) and isinstance(seconds, (float, int)) and
                             math.isfinite(seconds) and seconds >= 0 and
                             (self.usage_seconds is None or seconds >= self.usage_seconds))
                except OverflowError:
                    # A legal JSON integer can exceed isfinite's float range.
                    valid = False
                if not valid:
                    raise ValueError("invalid cumulative Live usage")
            self.usage_seconds = seconds
            if kind == "session.closed":
                self.finalized = True
                self.state = "closed"
                self.audio_enabled = False
                return VoiceEvent("closed")
            return VoiceEvent("usage")
        if self.state == "starting":
            raise live_receive_error('unexpected_startup_event', 'unexpected startup event')
        return VoiceEvent("control")

    def _response_event(self, envelope, after_gate):
        self.observe_managed_response(envelope)
        with self._pending_lock:
            self._response_event_locked(envelope, after_gate)

    def observe_managed_response(self, envelope):
        # Sideband observes only the created ID; the primary alone handles
        # tools and usage. Both paths share one deduplicating stop capability.
        stop = self._managed_response_stop
        if stop is not None:
            stop.observe(envelope)
            if stop.stop_event.is_set():
                self.stop_audio(resolve_pending=False)

    def _record_backend_usage(self, delegation_id, response_id, usage):
        # An empty entry preserves unknown usage after a backend failure. It
        # must not block later completions while the Live session is closing.
        if any(item.get("response_id") == response_id for item in self.backend_usage):
            self.delegation_diagnostics.append("duplicate response usage ignored")
            return
        self.backend_usage.append({"delegation_id": delegation_id, "response_id": response_id,
                                   "usage": copy.deepcopy(usage)})

    def _mark_backend_usage_unknown(self):
        # The budget sanitizer treats this payload-free marker as unknown, not
        # zero, and later valid usage must still be collected while closing.
        if not self._backend_usage_unknown:
            self.backend_usage.append({})
            self._backend_usage_unknown = True

    def _untracked_function_call(self, diagnostic, after_gate, call_id=None):
        self.delegation_diagnostics.append(diagnostic)
        self._mark_backend_usage_unknown()
        if not after_gate and not self._audio_gated:
            # There is no safe call/response association to apply it to. Answer
            # it as rejected, once, so the backend is not left waiting, and go on.
            self._note_live_error('backend_call_untracked', 'unknown', {})
            if (isinstance(call_id, str) and call_id and len(call_id) <= 256 and
                    call_id not in self._answered_untracked and len(self._answered_untracked) < 512):
                self._answered_untracked.add(call_id)
                self._send_reception_result(call_id, {"status": "rejected", "reason": "untracked function call"})

    def _response_event_locked(self, envelope, after_gate):
        delegation_id, nested = envelope.get("delegation_id"), envelope.get("event")
        self._observe("response_events")
        if isinstance(nested, dict):
            kind = nested.get("type")
            if kind == "response.created": self._observe("response_created")
            if kind == "response.completed": self._observe("response_completed")
            if kind == "response.output_item.done" and isinstance(nested.get("item"), dict) and nested["item"].get("type") == "function_call":
                self._observe("function_call_completed")
            # A failed/incomplete Responses stream is not a completed response.
            # Treat the nested error as a failure too, even without a reference;
            # never copy its server-supplied text, IDs or other payload fields.
            branches = {"response.failed": "backend_response_failed",
                        "response.incomplete": "backend_response_incomplete", "error": "backend_error"}
            if kind in branches:
                response = nested.get("response")
                response_id = response.get("id") if isinstance(response, dict) else None
                if not isinstance(delegation_id, str) or not delegation_id or not isinstance(response_id, str) or not response_id:
                    reference = 'missing'
                elif delegation_id in self.delegations and self.delegations[delegation_id]['response'] == response_id:
                    reference = 'matched'
                else:
                    reference = 'unmatched'
                # Existing budget sanitization treats this payload-free marker
                # as incomplete usage, not as a zero-cost completed response.
                self._mark_backend_usage_unknown()
                if after_gate or self._audio_gated:
                    # The owner already stopped media. Retain the failure and
                    # unknown cost, but keep draining within close's deadline
                    # for other Responses usage and the Live closed event.
                    self.delegation_diagnostics.append(branches[kind] + " after audio gate (" + reference + ")")
                    return
                # The delegated work failed; the conversation does not. Retire
                # that response so its delegation can start again, and drop
                # results it can no longer use.
                failure = (response.get('error') if isinstance(response, dict) else None) or nested.get('error') or nested
                self.delegation_diagnostics.append(branches[kind] + " recorded and skipped (" + reference + ")")
                if reference == 'matched':
                    state = self.delegations[delegation_id]
                    for call_id in list(state['pending']):
                        self._pending_reception.pop(call_id, None)
                    state.update(response=None, calls=0, completed=False, receipts=0, receipt_classes=set(), pending=set())
                    if (self._continuation_outstanding is not None and
                            self._continuation_outstanding[0] == delegation_id):
                        self._continuation_outstanding = None
                self._note_live_error(branches[kind], 'unknown', safe_server_error(failure))
                return
        is_function_call = (isinstance(nested, dict) and nested.get('type') == 'response.output_item.done' and
                            isinstance(nested.get('item'), dict) and nested['item'].get('type') == 'function_call')
        if not isinstance(delegation_id, str) or not isinstance(nested, dict) or delegation_id not in self.delegations:
            if is_function_call:
                self._untracked_function_call('unknown delegation for function call', after_gate,
                                              nested.get('item', {}).get('call_id'))
            else:
                self.delegation_diagnostics.append("unknown delegation or malformed event")
            return
        state = self.delegations[delegation_id]
        kind = nested.get("type")
        if state["quarantined"]:
            if kind == "response.completed" and isinstance(nested.get("response"), dict):
                response = nested["response"]
                if isinstance(response.get("id"), str) and isinstance(response.get("usage"), dict):
                    self._record_backend_usage(delegation_id, response["id"], response["usage"])
            if is_function_call:
                self._untracked_function_call('quarantined ambiguous delegation', after_gate, nested['item'].get('call_id'))
            else:
                self.delegation_diagnostics.append("quarantined ambiguous delegation")
            return
        if kind == "response.created":
            response = nested.get("response")
            response_id = response.get("id") if isinstance(response, dict) else None
            if self._managed_response_stop is not None and isinstance(response_id, str):
                try:
                    fingerprint = hashlib.sha256(response_id.encode('utf-8')).digest()
                except UnicodeError:
                    fingerprint = None
                if fingerprint in self._processed_managed_created:
                    if self._processed_managed_created[fingerprint] != delegation_id:
                        self._managed_response_stop.fail()
                        self._mark_backend_usage_unknown()
                        self.stop_audio(resolve_pending=False)
                    return
                if fingerprint is not None and len(self._processed_managed_created) < 1000:
                    self._processed_managed_created[fingerprint] = delegation_id
            if not isinstance(response_id, str) or not response_id or state["response"] is not None:
                self.delegation_diagnostics.append("invalid or concurrent response")
                state["quarantined"] = True
                for call_id, pending in list(self._pending_reception.items()):
                    if pending["delegation"] != delegation_id:
                        continue
                    del self._pending_reception[call_id]
                    state["pending"].discard(call_id)
                    self._send_reception_result(call_id, {**pending["last"], "status": "rejected",
                                                           "reason": "ambiguous delegation"}, pending["args"])
            else:
                state.update(response=response_id, calls=0, completed=False, receipts=0, receipt_classes=set())
                # The backend started responding to this delegation's continuation.
                if self._continuation_outstanding is not None and self._continuation_outstanding[0] == delegation_id:
                    self._continuation_outstanding = None
            return
        if kind == "response.output_item.done":
            item = nested.get("item")
            if not isinstance(item, dict) or item.get("type") != "function_call":
                return
            call_id, name, arguments = item.get("call_id"), item.get("name"), item.get("arguments")
            if state["response"] is None or not isinstance(call_id, str) or not call_id or len(call_id) > 256:
                self._untracked_function_call('invalid function call identity', after_gate, call_id)
                return
            if call_id in self.tool_calls:
                self._observe("duplicate_function_call")
                if self.tool_calls[call_id] != (delegation_id, state["response"]):
                    self._untracked_function_call('conflicting function call ownership', after_gate)
                else:
                    self.delegation_diagnostics.append("duplicate function call")
                return
            if len(self.tool_calls) >= 512:
                self.delegation_diagnostics.append("function call capacity exceeded")
                self._mark_backend_usage_unknown()
                if after_gate or self._audio_gated:
                    return
                # Silently dropping a valid call can let another delegation
                # continue while this required output is still missing: answer it.
                self._note_live_error('backend_call_capacity', 'unknown', {})
                self._send_reception_result(call_id, {"status": "rejected", "reason": "function call capacity exceeded"})
                return
            # A call ID is idempotent only within its original Response. A
            # collision elsewhere cannot borrow that Response's result output.
            self.tool_calls[call_id] = (delegation_id, state["response"])
            if after_gate or self._audio_gated:
                self.delegation_diagnostics.append("late function call from retired AI segment")
                return
            state["calls"] += 1
            audit_args = None
            if name not in {"record_reception_update", "propose_reception_update"}:
                result = {"status": "rejected", "reason": "unknown function"}
            else:
                try:
                    args = json.loads(arguments) if isinstance(arguments, str) else None
                    if (not isinstance(args, dict) or set(args) - {"question", "context_version"} != {"field", "operation", "value", "revision", "evidence"}
                        or ("context_version" in args and (name != "record_reception_update" or
                            args["context_version"] is not None and
                            (type(args["context_version"]) is not int or args["context_version"] < 0)))
                        or args["field"] not in {"name", "purpose", "callback"}
                        or args["operation"] not in ({"set", "append", "confirm", "refuse", "review"} |
                                                     ({"finish"} if getattr(self, "pc_fixed_reception", False) is True else set())
                                                     if name == "record_reception_update" else {"set", "append", "confirm", "refuse"})
                        or type(args["revision"]) is not int or args["revision"] < 0
                        or not isinstance(args["value"], str) or not isinstance(args["evidence"], str)
                        or not args["evidence"] or len(args["evidence"]) > 1024
                        or not isinstance(args.get("question", ""), str) or len(args.get("question", "")) > 1024):
                        raise ValueError("invalid arguments")
                    # JSON permits escaped lone surrogates, but the Rust
                    # protocol and retained transcript use UTF-8 text.
                    for text in (args["value"], args["evidence"], args.get("question", "")):
                        text.encode("utf-8")
                except (ValueError, TypeError, json.JSONDecodeError):
                    result = {"status": "rejected", "reason": "invalid arguments"}
                else:
                    # Validation failures are recoverable tool rejections. A
                    # callback failure can instead leave Rust's result unknown;
                    # let the media owner gate it rather than blaming arguments
                    # and continuing as if the proposal was rejected.
                    # Only the advertised Luna tool selects semantic handling.
                    # The old tool remains a compatibility path for scripted clients.
                    if name == "record_reception_update":
                        args["_semantic"] = True
                    audit_args = args
                    result = self._propose(delegation_id, call_id, args) if self.reception_proposal else {"status": "rejected", "reason": "reception not connected"}
            if result.get("status") == "pending":
                if len(self._pending_reception) >= PENDING_RECEPTION_LIMIT:
                    result = {**result, "status": "rejected", "reason": "pending capacity exceeded"}
                    self._send_reception_result(call_id, result, audit_args)
                else:
                    self._observe_pending(result.get("reason"))
                    delay = (2.5 if result.get("reason") in {"caller reply still settling", "output interval not yet confirmed"}
                             else PENDING_RECEPTION_SECONDS)
                    self._pending_reception[call_id] = {"delegation": delegation_id, "args": args,
                        "deadline": time.monotonic() + delay, "last": result}
                    state["pending"].add(call_id)
            else:
                self._send_reception_result(call_id, result, audit_args)
            # An applied proposal can invalidate an older pending revision.
            self._retry_pending_reception()
            return
        if kind == "response.completed":
            response = nested.get("response")
            if not isinstance(response, dict) or response.get("id") != state["response"] or state["response"] is None:
                self.delegation_diagnostics.append("unknown response completion")
                return
            if isinstance(response.get("usage"), dict):
                self._record_backend_usage(delegation_id, state["response"], response["usage"])
            state["completed"] = True
            self._continue_response(state, after_gate, trigger='response_completed')

    def _propose(self, delegation_id, call_id, args):
        """The reception's answer to a backend function call; never no answer.

        A failed or timed-out reception callback used to end the call and left
        the backend waiting for this output. Its result is unknown (Rust may
        have applied it; revisions guard a repeat): the backend is told so and
        asked to check again, and the call goes on.
        """
        try:
            return self.reception_proposal(delegation_id, call_id, args)
        except Exception:
            self.delegation_diagnostics.append("reception callback failed; answered as unknown")
            self._note_live_error('unknown', 'unknown', {})
            # Not a rejection: the operation may have been applied.
            return {"status": "unknown", "reason": "reception result unknown", "retry_required": True}

    def _send_reception_result(self, call_id, result, audit_args=None):
        if self.reception_diagnostic_observer is not None and audit_args is not None:
            try:
                self.reception_diagnostic_observer(call_id, audit_args, result)
            except Exception:
                # Diagnostics must never change the evidence or media decision.
                self.reception_diagnostics.append({"status": "diagnostic-unavailable"})
        status = result.get("status")
        if status == "applied":
            self._observe("proposal_applied")
        elif status == "rejected":
            self._observe("proposal_rejected")
            reason, code = result.get("reason"), result.get("result")
            category = (REJECTION_REASONS.get(reason) if isinstance(reason, str) else None) or (
                REJECTION_RESULTS.get(code) if isinstance(code, str) else None) or "other"
            self._observe(category, rejection=True)
        try:
            self.send({"type": "response.item.create", "item": {"type": "function_call_output", "call_id": call_id,
                       "output": json.dumps(result, ensure_ascii=False)}})
        except Exception:
            self._observe("receipt_send_failed")
            raise
        context = result.get('context')
        if (isinstance(context, dict) and type(context.get('version')) is int and context['version'] >= 0 and
                isinstance(context.get('call_record_id'), str) and context.get('ai_segment_id') == self.ai_segment_id):
            self._reception_context_delivered = (context['call_record_id'], self.ai_segment_id, context['version'])
        self._observe("receipt_sent")
        owner = self.tool_calls.get(call_id)
        state = self.delegations.get(owner[0]) if owner is not None else None
        if state is not None:
            state['receipts'] = state.get('receipts', 0) + 1
            state.setdefault('receipt_classes', set()).add(status if status in ('applied', 'rejected') else 'other')
        if status == "applied" and result.get("reception_complete") and self.reception_complete_hook:
            self.reception_complete_hook()

    def _continuation_context(self, state, trigger):
        # Sample under _pending_lock just before send. These are local
        # observations, not provider acknowledgements or an atomic gate check.
        def cardinality(value):
            return 'none' if value == 0 else 'one' if value == 1 else 'multiple'
        calls, receipts = state['calls'], state.get('receipts', 0)
        classes = state.get('receipt_classes', set())
        result_classes = ('none' if not classes else 'other' if 'other' in classes else
                          'mixed' if len(classes) > 1 else next(iter(classes)))
        with self._observation_lock:
            previous = self._observation_counts['continuation_sent']
        return {'trigger': trigger, 'calls': cardinality(calls),
                'local_results': 'all_sent' if calls == receipts else 'incomplete' if receipts < calls else 'inconsistent',
                'result_classes': result_classes,
                'other_observed_responses': cardinality(sum(
                    other is not state and other['response'] is not None for other in self.delegations.values())),
                'pending_outputs': cardinality(len(self._pending_reception)),
                'prior_continuations': cardinality(previous)}

    def _continue_response(self, state, after_gate=False, *, trigger='pending_retry'):
        if not state["completed"] or state["pending"]:
            return
        # response.create has no delegation ID: no backend continuation may
        # overtake an unresolved output from any concurrent delegation.
        if state["calls"] and self._pending_reception and not after_gate and not self._audio_gated:
            return
        # Nor may a second one be sent while an earlier continuation has not
        # yet started its backend response: an accepted response.create waits
        # for the backend, and is not to be sent again. It is sent on a later
        # pass, once a response starts or after CONTINUATION_SETTLE_SECONDS.
        if state["calls"] and not after_gate and not self._audio_gated and not state["quarantined"]:
            outstanding = self._continuation_outstanding
            if outstanding is not None and time.monotonic() < outstanding[1]:
                return
        if state["calls"] and not after_gate and not self._audio_gated and not state["quarantined"]:
            # Backend continuation only, not speech cancellation or playback completion.
            try:
                def send_continuation():
                    self.send({"type": "response.create"}, continuation_context=self._continuation_context(state, trigger))
                if self._managed_response_stop is None:
                    send_continuation()
                else:
                    try:
                        self._managed_response_stop.start_if_open(send_continuation)
                    except ValueError:
                        if not self._managed_response_stop.stop_event.is_set():
                            raise
                        state.update(response=None, calls=0, completed=False, receipts=0, receipt_classes=set())
                        return
            except Exception:
                self._observe("continuation_send_failed")
                raise
            owner = next((key for key, value in self.delegations.items() if value is state), None)
            self._continuation_outstanding = (owner, time.monotonic() + CONTINUATION_SETTLE_SECONDS)
            self._observe("continuation_sent")
        state.update(response=None, calls=0, completed=False, receipts=0, receipt_classes=set())

    def _retry_pending_reception(self, retired=False):
        with self._pending_lock:
            for call_id, pending in list(self._pending_reception.items()):
                state = self.delegations[pending["delegation"]]
                if retired or self._audio_gated:
                    result = {**pending["last"], "status": "rejected", "reason": "AI segment retired"}
                elif time.monotonic() >= pending["deadline"] and pending["args"].get('_semantic'):
                    # Return an unresolved-material receipt and the current
                    # application context, not a semantic rejection of assent.
                    # The bounded queue is released; the backend may re-review
                    # and make a new call if the material subsequently arrives.
                    result = self._propose(pending["delegation"], call_id,
                        {**pending["args"], "_material_timeout": True})
                    if result.get("status") == "pending":
                        result = {**result, "result": "error:evidence-pending", "retry_required": True,
                                  "reason": "caller material not yet available"}
                elif time.monotonic() >= pending["deadline"]:
                    # Do not apply a match that became visible after its deadline.
                    result = {**pending["last"], "status": "rejected", "result": "error:evidence",
                              "reason": "caller evidence timeout"}
                else:
                    retry_args = {**pending["args"], "_deadline": pending["deadline"]}
                    result = self._propose(pending["delegation"], call_id, retry_args)
                    if result.get("status") == "pending":
                        if pending['args'].get('_semantic') and time.monotonic() >= pending['deadline']:
                            result = {**result, "result": "error:evidence-pending", "retry_required": True,
                                      "reason": "caller material not yet available"}
                        else:
                            pending["last"] = result
                            continue
                del self._pending_reception[call_id]
                state["pending"].discard(call_id)
                self._send_reception_result(call_id, result, pending["args"])
                self._continue_response(state, retired)
            for state in self.delegations.values():
                self._continue_response(state, retired)

    def stop_audio(self, *, resolve_pending=True):
        # A local gate, not a promise that previously sent data is revoked.
        with self._transcript_lock:
            if not self._audio_gated:
                self._frozen_transcripts = copy.deepcopy(self.transcripts)
            self._audio_gated = True
            self.audio_enabled = False
        # A media owner may hold its route/console lock. A pending proposal can
        # already hold _pending_lock while waiting for that console lock, so it
        # must not be joined here. receive() or close() will retire it before
        # finalization; the gate flag already forbids backend continuation.
        if not resolve_pending:
            return
        try:
            self._retry_pending_reception(retired=True)
        except (OSError, ConnectionClosed, RuntimeError, ValueError):
            # A broken transport cannot be made to acknowledge a result. Do not
            # prevent local gating/finalization or pretend delivery succeeded.
            self.delegation_diagnostics.append("pending result delivery failed after gate")

    def close(self, timeout=2):
        try:
            return self._close(timeout)
        finally:
            self._write_timing()

    def _close(self, timeout=2):
        with self._close_lock:
            self.stop_audio()
            if self.finalized:
                self.transport.close()
                return True
            if self.state in {"closing", "finalization-unconfirmed"}:
                return False  # An unconfirmed close is never sent again.
            if self.state in {"new", "starting"}:
                self.transport.close()
                self.state = "finalization-unconfirmed"
                return False
            try:
                # The connected transport already buffers inbound events; the
                # media receiver has relinquished recv before this call. Keep
                # it open through the final usage and closed event, including
                # an event arriving immediately while send() is in progress.
                self.state = "closing"
                self.send({"type": "session.close"})
                deadline = time.monotonic() + timeout
                while not self.finalized and time.monotonic() < deadline:
                    self.receive(max(0.001, deadline - time.monotonic()))
            except (OSError, TimeoutError, EOFError, ConnectionClosed):
                pass
            finally:
                try:
                    self.transport.close()
                finally:
                    if not self.finalized:
                        self.state = "finalization-unconfirmed"
            return self.finalized
