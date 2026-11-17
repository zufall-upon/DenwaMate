# 合成音声による単回の受付試験

Windowsから既存のWSL環境を使用する。ブラウザ、マイク、実電話番号は使用しない。
既存の3 WAVをそのまま再利用し、用件・番号への確認回答には追加の合成WAVを使う。
それぞれ異なる文を合成したが、実AIのASRが異なる文として認識すると保証するものではない。
用件と番号をまとめて確認された場合は、両方の確認回答PCMを順に送り、両方の送信完了を待つ。
質問テキストの後に送られた非無音PCMと、同じcallの発信側で受け取ったPCMを照合してから返答する。
音声とテキストの語単位の対応や、人間の聴取を証明するものではなく、照合できない場合は未完了となる。
判定できない質問、訂正要求、架空番号の拒否は未完了として停止する。

## 1. 準備確認（課金・接続なし）

PowerShellで次を実行する。

```powershell
wsl.exe -d DenwaMate-Ubuntu-26.04 --user user --cd /home/user/_dev/DenwaMate --exec /home/user/_temp/DenwaMate/.sortie-env/python/bin/python -B tools/synthetic_dialogue_trial.py
```

これはWAVの形式・ハッシュと固定条件を検査するだけで、実AIの動作確認ではない。

## 2. 有料の一回を開始する条件

**固定価格期限は `2026-11-16T14:59:59Z`（2026年11月16日23:59 JST）である。**
この時刻以降、または期限を確認できない場合は開始しない。自動延長はしない。
本人が今回の更新を承認した価格根拠は、2026年11月15日に確認した
[Live](https://developers.openai.com/api/docs/models/gpt-live-1) と
[Responses](https://developers.openai.com/api/docs/models/gpt-6-luna) の公式情報。
時間制限は費用の上限保証ではない。Kubuntu側の別の期限へ置き換えたり、
フラグや環境変数で延長したりしない。

本人が過去・不明/未確定・未反映・今回見込みを含む累積30 USDの
外部予算を確認し、この合成入力でLiveとmanaged Responsesを一回使うことに明示同意した場合だけ、
次を一度実行する。金額はアプリで検算しない。保存キーと元台帳を使用し、台帳欠落・未確定・
一回権消費済みの場合は開始しない。

```powershell
wsl.exe -d DenwaMate-Ubuntu-26.04 --user user --cd /home/user/_dev/DenwaMate --exec /home/user/_temp/DenwaMate/.sortie-env/python/bin/python -B tools/synthetic_dialogue_trial.py --execute --confirm-synthetic --confirm-live-responses --confirm-external-budget
```

条件は `gpt-live-1` / `harema`、managed Responses `gpt-6-luna`、
出力1024、会話300秒・usage420秒。接続は一回で自動再接続しない。
通常は受付終了で停止し、不明な応答や待機期限でも停止・後処理を要求する。
Ctrl+Cで中断した場合や結果が不明な場合も、同じコマンドを自動的に再実行しない。
未確定の課金・終了状態は元台帳と既存の確認手順で扱う。

## 3. 結果を分けて読む

終了後のJSONでは次を別々に確認する。キー、音声、会話全文、生台帳は表示しない。

- `reception: saved-and-reloaded`：同じcallの確認済み受付を隔離履歴から再読込。
- `transcript: saved-and-reloaded`：同じcall/generationの双方の全文履歴を再読込。
- `call_end: confirmed`：同じcallの受付完了・チャネル終了・所有PBX停止を確認。
- `ledger: recorded`：元の課金台帳に実行結果を記録。請求額確定という意味ではない。
- `reception_save` / `transcript_save`：保存処理の観測状態。読込確認とは区別する。
- 成功判定には両方の保存状態が `saved` で、上記の読込・終話・台帳等の条件も必要。
- `failure`、`read-failed`、`unconfirmed`等：未完了または未確認。成功に読み替えない。

履歴は専用の `precall-auto-af10787e/synthetic-dialogue-history-v1` に隔離される。
漢字表記の一意認識、人間の聴取、実在する電話番号への着信はこの試験では証明しない。
`05000000000` は架空で、実AIが有効な番号として受け付けない場合もあり得る。
このloopbackの模擬検査が通っても、実APIのASR・会話品質・Responses成功は未検証のままである。
