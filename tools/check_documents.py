"""計画文書の構造・参照整合性を検査する。製品や外部接続は検証しない。"""

from pathlib import Path
import re
import time
from urllib.parse import unquote, urlsplit


started = time.monotonic()
ROOT = Path(__file__).resolve().parents[1]
EXPECTED = {
    "README.md",
    "docs/requirements-map.md",
    "docs/vision-and-scope.md",
    "docs/architecture.md",
    "docs/phase-1-plan.md",
    "docs/poc-local.md",
    "docs/browser-poc.md",
    "docs/hardware-trials.md",
    "docs/windows-poc.md",
    "docs/windows-visual-review.md",
    "docs/consultation-and-decisions.md",
    "docs/evidence-and-risks.md",
}
errors = []
documents = {}

for name in sorted(EXPECTED):
    path = ROOT / name
    if not path.is_file():
        errors.append(f"不足文書: {name}")
        continue
    text = path.read_text(encoding="utf-8")
    documents[name] = text
    if not text.startswith("# ") or not text.endswith("\n"):
        errors.append(f"見出しまたは末尾改行: {name}")
    if name != "README.md" and "2026-11-10" not in text:
        errors.append(f"基準日なし: {name}")
    fences = re.findall(r"^```.*$", text, flags=re.MULTILINE)
    if len(fences) % 2:
        errors.append(f"コードフェンス未閉鎖: {name}")
    if "\ufffd" in text or "\x00" in text:
        errors.append(f"文字化けまたはNUL: {name}")
    anchors = re.findall(r'<a id="([^"]+)"></a>', text)
    if len(set(anchors)) != len(anchors):
        errors.append(f"アンカー重複: {name}")

link_count = 0
for name, text in documents.items():
    for destination in re.findall(r"\[[^\]\n]+\]\(([^)\s]+)\)", text):
        parsed = urlsplit(destination)
        if parsed.scheme:
            if parsed.scheme not in {"http", "https"}:
                errors.append(f"未許可のリンク形式: {name}: {destination}")
            continue
        # Historical observations live outside the source tree. Check these
        # exact project evidence roots without copying or reading their bodies.
        external = Path(unquote(parsed.path))
        evidence_roots = (Path("/home/user/_temp/DenwaMate"), Path("/home/user/_archive/DenwaMate"))
        if external.is_absolute() and any(external.is_relative_to(root) for root in evidence_roots):
            if (".." in external.parts or not any(external.resolve().is_relative_to(root) for root in evidence_roots)
                    or not external.is_file() or parsed.fragment):
                errors.append(f"原結果リンクを確認できません: {name}: {destination}")
            else:
                link_count += 1
            continue
        target = (ROOT / name).parent / unquote(parsed.path) if parsed.path else ROOT / name
        target = target.resolve()
        if not target.is_relative_to(ROOT):
            errors.append(f"範囲外リンク: {name}: {destination}")
            continue
        if not target.is_file():
            errors.append(f"リンク先なし: {name}: {destination}")
            continue
        if parsed.fragment:
            target_text = target.read_text(encoding="utf-8")
            if f'<a id="{unquote(parsed.fragment)}"></a>' not in target_text:
                errors.append(f"明示アンカーなし: {name}: {destination}")
        link_count += 1

requirements = documents.get("docs/requirements-map.md", "")
for number in range(1, 12):
    if not re.search(rf"^\| R{number} \|", requirements, re.MULTILINE):
        errors.append(f"要求対応表不足: R{number}")

scope = documents.get("docs/vision-and-scope.md", "")
rows = re.findall(r"^\| (F\d{2}) \| ([^|]+) \| ([^|]+) \| ([^|]+) \|$", scope, re.MULTILINE)
expected_ids = [f"F{n:02}" for n in range(1, 14)]
if [row[0] for row in rows] != expected_ids:
    errors.append("範囲表F01〜F13が不足・重複・順序不整合")
for index, label, category, gate in rows:
    expected_category = "初版必須" if int(index[1:]) <= 9 else "第2フェーズ以降"
    if category.strip() != expected_category:
        errors.append(f"初版／後続の区分不整合: {index}")
    if expected_category == "初版必須" and not re.search(r"phase-1-plan.md#g[0-7]", gate):
        errors.append(f"検証ゲート参照なし: {index}")
if not any(index == "F13" and label.strip() == "ママ対応UX" for index, label, _, _ in rows):
    errors.append("ママ対応UXの後続範囲記載なし")

plan = documents.get("docs/phase-1-plan.md", "")
for number in range(8):
    section = re.search(rf'<a id="g{number}"></a>\n(.*?)(?=<a id="g\d"></a>|\Z)', plan, re.DOTALL)
    if not section or "完了条件" not in section.group(1):
        errors.append(f"ゲートまたは完了条件なし: G{number}")

# 優先順位の必須記述と区切りを検査する。全文の意味的な妥当性は別途点検する。
poc_anchor = '<a id="poc-complete"></a>'
if not (0 <= plan.find('<a id="g4"></a>') < plan.find(poc_anchor) < plan.find('<a id="g5"></a>')):
    errors.append("技術PoC完了条件と製品化の区切り不足")
for required in (
    "G0の最小準備 → G1〜G4の技術PoC → 動作PoC後のG5〜G7",
    "PoC合格に含めない",
    "本格的なセキュリティ／プライバシー・権利・接続適合性",
    "未実施・未検証",
):
    if required not in plan:
        errors.append(f"PoC優先区分の必須記述なし: {required}")

decisions = documents.get("docs/consultation-and-decisions.md", "")
for number in range(1, 40):
    if f'<a id="d{number:02}"></a>' not in decisions:
        errors.append(f"決定IDなし: D{number:02}")
for required in (
    "未採用", "未送信", "generating: false", "Goal → Constraints → Observed facts → Question",
    "### D10：計画要約の追加相談 — 送信済み・回答完了",
    "評価対象は提示要約", "今回の修正候補へのレビューではない",
    "まずは技術PoC最優先で。セキュリティやプライバシーは動くものが出来てから。重要！",
    "### D20：非同期音声統合・独立方式評価",
    "### D21：並行入力・第5回独立技術評価",
    "### D22：携帯音声経路・第6回独立技術評価",
    "### D23：受付更新と同一着信での交代・第7回独立技術評価",
    "### D24：断片をまたぐ受付根拠・第8回画像付き技術相談",
    "### D25：公開サイトから継続利用までの統合UX — ユーザー了承済み",
    "### D26：Live incomingのブラウザ交代・携帯module配置 — 第9回技術相談を局所採用",
    "### D27：API設定の本人入力・第12回実画像相談",
    "### D28：電話なし相手役・第13回実画像相談",
    "### D29：Dots発信者役・第14回の音声テスト基盤相談",
    "### D30：電話なし試験画面・第15回の実画像UX評価",
    "### D31：実AI開始失敗の分類・第16回独立技術評価",
    "### D32：会話文字の可視化・第17回実画像相談",
    "### D33：第18回実画像UX評価と第4回実AI観測",
    "### D34：受付委譲と到達観測・第19回独立技術評価",
    "### D35：本人のDots優先・第20回独立評価",
    "### D36：キー保存・30米ドル予算と第21回独立評価",
    "### D38：初回導線・第22回PC/狭幅実画像相談",
    "### D39：第23回実画像相談 — Dotsの音声準備を通常画面へ",
    "poc-api-phone-free-d15.png", "fff432c41118d63f77995c379f117eaa940c0ae500b828945cd6ce527931a0b4",
    "poc-api-before-d12.png", "8438d189beb56da8a0a636025fe61bc0c34653ba63a963e63adbe3ca4d7c9590",
    "mobile-activation.modules.conf", "poc-incoming-live-local.png",
    "OK、それで実装していくようにドキュメント整備も踏まえてユーザービジョンUXとして伝えてね",
    "ux-consulted-2026-11-11/poc-incoming-d24.png",
    "0c2fe33217f91f291ddbc0004a4b7542b84546af9a8f72be480f0c776dca0994",
    "Answer→AudioSocket", "取得前は未保全", "聴取は未確認",
):
    if required not in decisions:
        errors.append(f"相談記録の状態・根拠不足: {required}")

# 了承済みUXの保持を検査する。導入・実行・利用者試験の合格判定ではない。
ux_sections = (
    ("docs/vision-and-scope.md", "integrated-ux"),
    ("docs/architecture.md", "ux-boundaries"),
    ("docs/phase-1-plan.md", "integrated-ux-acceptance"),
    ("docs/consultation-and-decisions.md", "d25"),
)
for name, anchor in ux_sections:
    text = documents.get(name, "")
    section = re.search(rf'<a id="{anchor}"></a>\n(.*?)(?=\n## |\n<a id=|\Z)', text, re.DOTALL)
    if not section:
        errors.append(f"統合UX節なし: {name}: {anchor}")
        continue
    for required in (
        "公開LP", "Windows", "初期設定", "OpenAI API", "挨拶", "音声",
        "交代", "履歴", "更新", "再設定", "診断", "実行環境は分離",
        "権限確認", "再起動", "HGW設定", "Bluetoothペアリング",
        "PoC後", "未検証",
    ):
        if required not in section.group(1):
            errors.append(f"統合UXの必須記述なし: {name}: {required}")

# Dotsは未接続の試験手段として記録する。実経路や会話品質の合格判定ではない。
dots_sections = (
    ("docs/vision-and-scope.md", "dots-test-scope", (
        "Dots", "Kubuntu", "PipeWire", "二系統", "手動", "出荷必須条件ではなく",
        "直接通話API/SIP", "人間", "未実施",
    )),
    ("docs/phase-1-plan.md", "dots-test", (
        "Dots", "Kubuntu", "PipeWire", "二系統", "手動", "BとC", "打切り/代替",
        "Live＋Responses合計500円以内", "元状態復旧", "call=None", "未検証",
    )),
    ("docs/hardware-trials.md", "dots-bridge", (
        "Dots", "Kubuntu", "PipeWire", "二系統", "手動", "virtual source",
        "所有ID", "元状態復旧", "echo", "打ち切り", "今回の実API接続",
    )),
)
for name, anchor, required_terms in dots_sections:
    text = documents.get(name, "")
    section = re.search(rf'<a id="{anchor}"></a>\n(.*?)(?=\n## |\n<a id=|\Z)', text, re.DOTALL)
    if not section:
        errors.append(f"Dots試験計画節なし: {name}: {anchor}")
        continue
    for required in required_terms:
        if required not in section.group(1):
            errors.append(f"Dots試験計画の必須記述なし: {name}: {required}")

evidence = documents.get("docs/evidence-and-risks.md", "")
for number in range(1, 11):
    if f'<a id="s{number}"></a>' not in evidence:
        errors.append(f"資料IDなし: S{number}")

# 文書検査の構造条件を維持しつつ、現在のローカルPoC成果物を明示する。
allowed = EXPECTED | {
    "fixtures/greeting.wav", "src/main.rs",
    "fixtures/incoming_reception_synthetic.json",
    "tools/check_documents.py", "tools/check_poc.py", "tools/setup_poc.sh",
    "tools/voice_ai.py", "tools/private_audio.py", "tools/live_transport.py", "tools/trial_media.py", "tools/poc_server.py", "tools/check_voice_contract.py",
    "tools/check_console.py", "tools/check_browser.py", "tools/check_trial_media.py", "tools/check_budgetless_ui.cjs",
    "tools/check_foolproof_ui.py", "tools/check_pipewire_routes.py", "tools/desktop_dots.py", "tools/desktop_dots_trial.py", "tools/dots_nonbilling_probe.py", "tools/dots_output_diagnose.py",
    "tools/SYNTHETIC_DIALOGUE_TRIAL.md", "tools/synthetic_dialogue_trial.py",
    "tools/windows_launcher.py", "tools/check_windows_launcher.py",
    "tools/dots_isolated_launcher.py", "tools/media_diagnostics.py",
    "tools/make_windows_bundle.py", "tools/start_wsl_poc.sh", "tools/budget_transfer.py", "tools/plan_browser_trial.py", "tools/private_browser_short_trial.py",
    "web/index.html", "web/app.js", "web/audio-worklet.js", "web/style.css",
    # アイコンの元ファイルと、make_icons.pyがそこから作るアイコン
    "docs/images/denwamate-icon.png", "web/favicon.ico", "web/apple-touch-icon.png", "installer/ubuntu/denwamate.png",
    "docs/images/poc-desktop.png", "docs/images/poc-narrow.png",
    "docs/images/denwamate-banner.svg", "docs/images/denwamate-stack.svg", "docs/images/denwamate-hero.jpg", "docs/images/denwamate-history.png", "docs/images/denwamate-meeting.svg", "docs/images/denwamate-message.svg", "docs/images/denwamate-proxy-screen.jpg",
    "docs/images/poc-320.png", "docs/images/poc-speech-ended.png", "docs/images/poc-incoming.png",
    "docs/images/poc-incoming-live-local.png",
    "tools/make_speech_fixtures.py", "tools/speech_media.py", "tools/check_speech_scenario.py",
    "tools/probe_readiness.py", "tools/check_readiness.py",
    "tools/live_trial.py", "tools/sip_registration.py", "tools/check_registration.py", "tools/mobile_adapter.py",
    "tools/setup_mobile.py", "tools/mobile_profile.py",
    "tools/asterisk_ami.py", "tools/incoming_trial.py", "tools/check_incoming.py",
    "tools/api_setup.py", "tools/check_api_setup.py", "tools/private_store.py", "tools/api_budget.py", "tools/reception_history.py", "tools/local_caller.py", "tools/external_pcm_bridge.py", "tools/external_audio.py", "docs/images/poc-api-setup-local.png", "docs/images/poc-api-setup-phone-free.png",
    "fixtures/speech/manifest.json", "fixtures/speech/caller.wav", "fixtures/speech/prompt.wav", "fixtures/speech/operator.wav",
    "docs/fixed-line-handset-handoff.md", "docs/mama-private-ui.md", "docs/mobile-phone-handoff.md",
    "docs/windows-phone-render-320b-20261202.md", "docs/windows-phone-render-960b-20261202.md", "fixtures/reception-closing.wav",
    "tools/check_gemini_live.py", "tools/check_gemini_setup.py", "tools/check_mama_ui.py",
    "tools/gemini_live.py",
    # Windowsの電話受付（2026-12-02以降）
    "tools/windows_phone/AppxManifest.xml", "tools/windows_phone/Assets/Logo150.png", "tools/windows_phone/Assets/Logo44.png",
    "tools/windows_phone/Assets/StoreLogo.png", "tools/windows_phone/NormalRelay.cs", "tools/windows_phone/WorkerAlias.cs",
    "tools/windows_phone/activation_pipe.hpp", "tools/windows_phone/build_package.ps1", "tools/windows_phone/call_input.hpp",
    "tools/windows_phone/check.ps1", "tools/windows_phone/check_clock_slew.py", "tools/windows_phone/check_exchange.py",
    "tools/windows_phone/check_headset_switch.py", "tools/windows_phone/check_headset_renewal.ps1", "tools/windows_phone/device_check.py",
    "tools/windows_phone/check_peer.py", "tools/windows_phone/check_reception.py", "tools/windows_phone/closing.hpp",
    "tools/windows_phone/check_worker_update.ps1",
    # 最新版に更新する入口（テスト用のフォルダ）
    "tools/windows_update/DenwaMate.cmd", "tools/windows_update/check_update.ps1",
    # Windowsのタスクトレイ常駐
    "tools/windows_tray/DenwaMateTray.cs", "tools/windows_tray/app.manifest", "tools/windows_tray/build_tray.ps1",
    "tools/windows_tray/denwamate.ico",
    "tools/windows_tray/make_icons.py", "tools/windows_tray/check_notice.ps1",
    "tools/windows_phone/headset_switch.ps1", "tools/windows_phone/headset_switch.py", "tools/windows_phone/install_headset_switch.ps1",
    "tools/windows_phone/lifecycle_peer.cpp", "tools/windows_phone/media.hpp", "tools/windows_phone/media_selftest.cpp",
    "tools/windows_phone/normal_parent.ps1", "tools/windows_phone/normal_policy.py", "tools/windows_phone/normal_release.py",
    "tools/windows_phone/normal_standby.hpp", "tools/windows_phone/package_status.py", "tools/windows_phone/phone_call.hpp",
    "tools/windows_phone/phone_peer.py", "tools/windows_phone/reception_frame.hpp", "tools/windows_phone/registration.hpp",
    "tools/windows_phone/standby.py", "tools/windows_phone/supervisor.py", "tools/windows_phone/unanswered.hpp",
    "tools/windows_phone/worker.cpp", "tools/windows_phone/worker_link.hpp", "tools/windows_phone/worker_link.py",
    # インストーラー（Windows版・Ubuntu版）
    "docs/installer-ubuntu.md", "docs/installer-windows.md",
    "installer/ubuntu/denwamate-start", "installer/ubuntu/denwamate-stop",
    "installer/ubuntu/install.sh", "installer/ubuntu/uninstall.sh",
    "installer/windows/Build-WindowsInstaller.ps1", "installer/windows/Install.cmd", "installer/windows/Install.ps1",
    "installer/windows/Uninstall.cmd", "installer/windows/Uninstall.ps1", "installer/windows/build-bridge.sh",
    "installer/windows/PhoneWorker.ps1", "installer/windows/Enable-PhoneReception.ps1", "installer/windows/Enable-PhoneReception.cmd",
    # 固定電話（ひかり電話のルーター）受付と、その通信設定
    "installer/windows/FixedLineNetwork.ps1", "installer/windows/Enable-FixedLine.cmd", "installer/windows/Enable-FixedLine.ps1",
    "tools/windows_phone/check_install_unattended.ps1", "installer/ubuntu/fixed-line-firewall.sh",
    "tools/fixed_line.py", "tools/check_fixed_line.py", "tools/check_fixed_line_ui.py", "tools/check_ubuntu_firewall.py",
    "tools/windows_phone/check_fixed_line_network.ps1",
    # Windows用スクリプトのCRLFを行末空白と数えないための指定
    ".gitattributes",
    "installer/windows/wsl-setup.sh", "installer/windows/wsl-stop.sh", "installer/windows/wsl-uninstall.sh",
}
# Git管理領域は成果物ではない。.gitignoreはGit管理前の配布物にはない場合もある。
actual = {str(path.relative_to(ROOT)) for path in ROOT.rglob("*")
          if not path.is_relative_to(ROOT / ".git") and path.is_file()
          and not (path.parent == ROOT / "tools/__pycache__" and path.suffix == ".pyc")}
differences = (allowed - actual) | (actual - allowed - {".gitignore"})
if differences:
    errors.append(f"予定外／不足の成果物: {sorted(differences)}")

if errors:
    raise SystemExit("\n".join(errors))
print(f"PASS: 文書{len(documents)}件、検査済参照{link_count}件、要求R1〜R11、範囲F01〜F13、ゲートG0〜G7、決定D01〜D39、資料S1〜S10の構造・参照とPoC優先区分・統合UX・Dots試験計画の必須記述")
print(f"ELAPSED: {time.monotonic() - started:.3f}s")
print("対象外: 内容の意味的な妥当性、外部URL疎通、製品動作、API、実通話、法令・接続適合性")
