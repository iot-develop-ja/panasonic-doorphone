# 音声送信（外出モードの自動応答）の調査メモ

## 分かっていること
- 音声は PCMA（PT8）、8kHz、20ms、160バイト。映像と同じく、RTPヘッダ以外を `xorData` で繰り返しXORする
- モニター（`connect` の `connectKind: 2`）のSDPオファーは音声が `sendrecv`（`viana/sdp.py`）。送信の仕組みは既にある（`MonitorSession.send_audio` → `RtpSender`）
- 送信側のSSRCはキープアライブと同じ。キープアライブ（CC=3、SSRC=pairingId）は音声ポートにも5秒ごとに必要
- 公式アプリのデコンパイル結果（temp/dpc）では、通話中の声の送信は、アプリ側のマイクのミュート解除（`setMicMutedForUser(false)`）だけで始まる。専用の要求は、grepした範囲では見つからなかった（網羅はしていない）（SDK内部の通話は `connect` の `connectKind` 1=親機と通話 / 2=モニター / 4=資源制御 / 5=録画メモ）
- 親機と通話する要求は `connect`（`connectKind: 1`、`deviceType` が BASESET）。`sendRequestTalkExtension` がそれ
- 今回追加: `viana/audio.py`（WAV/生A-lawを160バイトのフレームにして、20ms間隔で `send` に渡す）とテスト

## 分かっていないこと
1. **呼び鈴の通話に「応答」する要求の形**。呼び鈴は親機がSDP付きの通知を配るだけで、その呼び出しに声を載せる要求は未確認（`connect` kind 1 か、`answer` を含む別のkickの可能性）
2. 呼び鈴の音声ポートに送って、親機が玄関子機へ流すか。音声ポートのキープアライブの要否
3. 他の端末（親機・他のスマホ）が先に応答したかを知る通知の形。`answeringDevice` / `answer` という項目名がアプリにあるが、通知側は未確認
4. モニター接続で送った声が、呼び出し中の玄関子機から出るか

## 確かめる手順（ユーザーにお願いする）
前提: C330は従来どおり（Frida `fcm.js` + `ssl_hook.js`、tcpdump）。HAのドアホン連携は一時停止。
1. HAのドアホン連携を無効にして、C330で公式アプリを起動し、Fridaのssl_hookとtcpdumpを開始する
2. 玄関で呼び鈴を押す
3. アプリの着信画面で「応答」をタップして、数秒話す
4. 「終了」をタップする
5. ログの `connect` / `connectChange` / `answer` を含むkickの本文と、親機への音声UDP（ポートと先頭バイト）を取り出す
6. 同じことを、親機の画面で先に応答した場合（他端末応答）でも1回やる

## 結果（2026-12-22 実機で確認）
玄関子機から音が出た。必要だったのは次の2つ。
1. 音声RTPの先頭バイトを `0x83`（CC=3）にする（キープアライブと同じ印。`0x80` では出なかった）
2. モニター接続（`connect` の `connectKind: 2`）の後に `connectChange`（`attr`: `deviceInfo` と `connectKind: 1`、SDPなし）を送って通話にする

公式アプリは接続直後から音声（無音）を流し続け、マイクを押すと同じ流れで声が入る。試験の音は大きく出るので、音量10%程度から試す。
未確認: 呼び鈴の呼び出しへの応答、他の端末が応答済みかの判定、`connectChange` で通話をやめる要求。

## 呼び鈴への応答（2026-12-25 公式アプリの記録で確認）

公式アプリの「応答」は、呼び鈴中に `connect` を `connectKind: 1`、`deviceInfo` は `door` 1、SDPあり（音声 `sendrecv`）で送る。`connectChange` は送らない。音声RTPの先頭バイトは `0x83`。終了は `disconnect`（`disconnectKind: 0`）。

試験ツールは `tools/viana_ring_answer.py`。2026-12-25の実機試験で、このツールの応答が親機に受け付けられ、音量10%の試験音が玄関子機から聞こえることを確認した。

未確認・注意点:

- 別の端末が先に応答した場合の動き
- 公式アプリが応答直後に異常終了すると、通話をつかんだままになる。アプリを強制停止して解放した
- 受信映像は640x480で再生できるが、要約の `video_frames` は0になる。親機のNALにスタートコードが付いていて二重になるため（推定）

## 他の端末が応答した場合（解析のみ）

公式アプリは `notifyState` の `callStateArray` から自分の枠（`smartPNo`）の `mainCall` を読み、`deviceName` と `isRingSetting` で状態を決めている。解析した範囲では「他の端末が応答した」という専用の通知は見つからない。応答後に各枠の値がどう変わるかは未確認。

次の実機試験では、親機で応答して変化を記録する。

```
python tools/viana_ring_answer.py --base-ip <親機> --sip-terminal 23 --observe 30
```
