# 定期リコンサイル（例）

リコンサイルは、実行されて初めて守りになります。これは
リコンサイラ（`../reconciler/`）を定期実行するための雛形です。
実行場所はエージェントの手の届かないホストです — チェッカーが、
チェック対象の環境の内側に住んでいては意味がない、というのが
全体の要点です。

## systemd（サービス＋タイマー）

`/etc/systemd/system/sekisho-reconcile.service`：

```ini
[Unit]
Description=sekisho reconciler (read-only)
After=network-online.target
OnFailure=sekisho-reconcile-alert@%n.service

[Service]
Type=oneshot
User=sekisho-check
WorkingDirectory=/srv/sekisho
ExecStart=/usr/bin/python3 /srv/sekisho/reconciler/reconcile.py \
    --config /srv/sekisho/targets.json
StandardOutput=append:/var/log/sekisho/reconcile.jsonl-stream
StandardError=append:/var/log/sekisho/reconcile.log
```

リコンサイラはターゲットごとに JSON レポートを stdout へ、人間
向けの要約を stderr へ出します。上の 2 つの `append:` ファイルで
両者を分けて残します。ローテーションは通常のログと同様に。

`/etc/systemd/system/sekisho-reconcile.timer`：

```ini
[Unit]
Description=Run the sekisho reconciler hourly

[Timer]
OnCalendar=hourly
Persistent=true

[Install]
WantedBy=timers.target
```

有効化は `systemctl enable --now sekisho-reconcile.timer`。

終了コードの扱いには正直な注意が 1 つあります：systemd の
`OnFailure=` は **0 以外のあらゆる終了**で発火し、リコンサイラの
非ゼロは 2 種類あります — **2**（不一致が見つかった：この
スケジュールが存在する理由であるアラーム）と **1**（リコンサイル
自体の失敗：gh のエラー、不正な入力、ファイル欠落）。どちらも
注意に値しますが別の出来事であり、アラート経路はどちらが発火
したかを伝えるべきです。下のラッパーは両者を区別します：

`/usr/local/bin/sekisho-reconcile-run`：

```bash
#!/usr/bin/env bash
# Exit 2 = mismatches (page the keeper). Exit 1 = the checker
# itself broke (a different, quieter ticket). Exit 0 = silence.
set -u
OUT="$(mktemp)"
/usr/bin/python3 /srv/sekisho/reconciler/reconcile.py \
    --config /srv/sekisho/targets.json >"$OUT" 2>>/var/log/sekisho/reconcile.log
rc=$?
case "$rc" in
  0) ;;
  2) cat "$OUT" | /usr/local/bin/sekisho-alert "sekisho: unmatched changes found" ;;
  *) echo "reconciler failed (exit $rc)" | /usr/local/bin/sekisho-alert "sekisho: reconciler error" ;;
esac
rm -f "$OUT"
exit "$rc"
```

区別が欲しい場合はサービスの `ExecStart` をラッパーに向けて
ください。`sekisho-alert` はここではあえて規定しません —
メールでもチャットの Webhook でもチケットでも、人間が実際に
読むものなら何でも構いません。

## cron（同じ考え方を小さく）

```cron
# sekisho reconciler: hourly, alert on mismatch (exit 2) or error (exit 1)
17 * * * * sekisho-check /usr/local/bin/sekisho-reconcile-run
```

cron は出力を `MAILTO` 宛にメールします。上のラッパーは人手が
要る経路でのみ出力するので、cron メールとラッパーのアラートは
代替であって重複ではありません — どちらか一方を選んでください。

## 運用ノート

- **読み取り専用の資格情報。** リコンサイラは読むだけです。
  チェッカー用ホストの `gh` CLI には、対象リポジトリへの
  読み取り専用アクセス（contents / pull requests の読み取り）を
  持つ fine-grained トークンを、チェッカー用ユーザー自身の
  `gh` 設定に格納してください — エージェントの資格情報では
  決してなく、書き込みトークンでもありません。`ls-remote`
  プロバイダ（`--provider ls-remote`）では、公開リポジトリなら
  匿名アクセスで足ります。
- **独立性。** エージェントと承認サービスとは別のホスト
  （最低でも別のユーザー）で実行してください。エージェントが
  止めたり、編集したり、餌を与えたりできるチェッカーは飾りです。
- **記録のパス。** `targets.json` はブリッジがエクスポートする
  ゲート記録ファイル（`../bridge/` 参照）を指します。チェッカー
  が読めて、エージェントが書けない状態を保ってください。
- **間隔。** 毎時が妥当な既定値です。正しい間隔は「検出されない
  迂回が痛手になるまでの時間より短い」ことです。検出ウィンドウ
  は実在し、`../docs/CLAIMS.md` に明記されています — 間隔を
  詰めてもリコンサイルが予防にはなりません。
- **終了コード 2 は所見であって評決ではありません。** 記録と
  世界が食い違っている、という意味です。どう食い違ったかを
  結論づける前に、レポートの JSON（上のログに残ります）で
  調査してください。
