# 要求との対応

基準日：2026-11-10。開発時点の要求と記録の対応表。

| 現在の要求 | 主な成果・記録 | 到達と残る境界 |
| --- | --- | --- |
| R1 | [ローカル通話](poc-local.md)、[ブラウザ音声](browser-poc.md)、[計画](phase-1-plan.md) | 文書から実装・試験へ進んだが、実機/実AIを含む技術PoC全体は未達。本格的な安全性対応は後段 |
| R2 | [初版範囲](vision-and-scope.md)、[構成](architecture.md) | 既存番号・追加電話契約不要・Windows導入を目指す。固定側資産は保持し今回の携帯自作scopeと区別。ローカル部分成立を製品完成へ読み替えない |
| R3 | [方式D18](consultation-and-decisions.md#d18)、[画像D19](consultation-and-decisions.md#d19)、[非同期D20](consultation-and-decisions.md#d20) | 指定ChatGPTへ親が実相談。採否・理由・変更・観測/未検証を保存。小さな実装で承認待ちにしない |
| R4 | [実画面画像と相談反映](browser-poc.md)、[後続範囲](vision-and-scope.md) | 指定ChatGPTへの実画像相談は完了。反映後の画像も作成・直接点検。F10〜F13・長期/収益仮説は初版へ混ぜない |
| R5 | [実行と片付け](browser-poc.md) | 指定私有領域を使用。試験プロセス/中間物を解放し、再現runtimeと必要キャッシュを保持 |
| R6 | [到達と未達](browser-poc.md)、[検証ゲート](phase-1-plan.md) | 同じMissionの累積枠内で実装・修正・検証を続行。機器/API未許可や画像橋渡しを達成済みにしない |
| R7 | [統合UX](vision-and-scope.md#integrated-ux)、[責務分離](architecture.md#ux-boundaries)、[受入条件](phase-1-plan.md#integrated-ux-acceptance)、[了承記録D25](consultation-and-decisions.md#d25) | 公開LPからWindows導入・初期設定・日常利用・更新までを後続計画へ反映。環境分離と本人操作を明示し、実装済み・UX検証済みにはしない |
| R8 | [実AIの単回条件](browser-poc.md#api-setup)、[公式照合D28](consultation-and-decisions.md#d28) | Live＋Responses合計500円以内で計画。予算選択だけでは開始せず、本人条件・許可が必要。時間/usage停止は厳密な金額保証ではない |
| R9 | [ローカル設定・単回runner](browser-poc.md#api-setup)、[第12回D27](consultation-and-decisions.md#d27) | UI入力から既存runnerまで非課金で検査済み。一般利用者へkey-file/envを要求しない。実API認証は未検証 |
| R10 | [本人条件](hardware-trials.md#trial-conditions) | 本人への質問は一度に一つ。秘密キーやSIPパスワードをチャットへ貼らせない |
| R11 | [Dotsの試験計画](phase-1-plan.md#dots-test)、[接続・停止・復旧](hardware-trials.md#dots-bridge)、[再相談D29](consultation-and-decisions.md#d29) | 添付2画像と指定Chat原相談を参照して実相談済み。汎用二方向音声を候補とし、Dots対応を出荷条件や人間との実通話の証明にしない。通話・経路・仮想マイク選択は未検証 |
