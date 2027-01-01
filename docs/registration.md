# VL-MWD505 の登録と通話

[jethac README](https://github.com/jethac/panasonic-doorphone-connect) と
[PROTOCOL.md](https://github.com/jethac/panasonic-doorphone-connect/blob/main/docs/PROTOCOL.md)
（後者はローカル写し）、公式アプリの静的調査に基づく。実機未検証。

## 登録

1. ModelInterface.java の SEARCH_DEST_PORT_CMJ は 50006。資料では UDP ブロードキャストで TCP 待受ポートを通知し、親機が IP、MAC、型番、状態を返す。状態 1 はペア操作中。試作では指定 IPv4 と状態を確認する。送信元 IP だけでは本人性を保証できないため、実用時には親機の確認画面も必要。
2. 同ファイルの createMacAddress は UUID の先頭12桁を区切り付きにし、createOwnMacAddress は保存済み設定も参照する。試作では新規用に区切りを除いた小文字を使う。HTTPS の GETID で取得する dispID は別の16桁の数字列。先頭ゼロを保持する。発行時の kiki.dat も常時接続に必要で、IDだけを保存しても通話できない。
3. UDP 5060 の SIP MESSAGE Register で擬似MACと名前を送り、割当番号（21〜28）で Digest MD5 の REGISTER を行う。資料では有効期間30秒、15秒ごとに更新。NOTIFY にも200を返す。
4. HTTPS CGI 107 に loginPassword、108 に VIANA ID と証明書を渡す。108 は空応答の場合があり、親機側 VIANA ID の取得方法と成功判定は要確認。既存 api.py の _post は sipnum に子機ID全体を渡す。試作も両要求に「擬似MAC@dispID」を使う仮説。SIP の番号とは別。既存操作の成功だけでは親機が両部分を照合するか、登録中も同じ形式かは確定できない。

試作で通信を実装したのは探索のみ。Backend の mint は外部注入したアプリ認証情報を使う想定。資料では User-Agent、X-DAC、X-PW の生成にアプリ共通情報を使い、README は共通秘密の由来をネイティブライブラリとしている。APK の org/viana/p2pmwlib と libp2papl_api.so は確認したが、生成箇所や各ヘッダーとの対応は未確定。再配布許諾とサービス利用条件が未確認で、流用や一括失効の影響もあるため値・抽出物は公開しない。運用前に利用可否を確認し、秘密はログ、診断、リポジトリから除外する。

次は承認後に一度だけ登録し、発行結果を保護して保存する方式と中断後の再開を検証する。途中失敗時はスロットを確認するまで再試行しない。HA 設定画面への接続はその後とする。

## HAへの追加順

|段階|必要な処理|HAと難易度|
|---|---|---|
|1 呼び鈴|接続先を取得し WSS で認証後、XML 認証。再接続時に接続先を再取得。notifyState 内の mainCall.isRingSetting の立ち上がりを検出し、重複を抑止|event をトリガーにする。継続状態が必要なら binary_sensor。高|
|2 映像|クラウドの connect で SDP を交換し、LAN の RTP を受信。SDP のセッション情報で8バイト反復 XOR を処理し、H.264 を再構成。終了は disconnect|camera に HA stream が読めるローカル配信元を用意。高|
|3 応答|着信中のみ接続し connectChange で送話へ移行。録音応答には PCMA の RTP 送出も必要。着信時の応答成立条件と他子機との競合は要検証|answer と hangup サービス。自動化は初期無効、時間制限と切断処理を設ける。非常に高|

呼出制御はクラウド経由で、LAN の SIP INVITE 待受だけでは検知できない。
asyncio と aiohttp で探索・HTTPS・WSS は扱える。SIP 更新とメディアのパケット欠落処理、時刻管理、再配信は別途必要。HA 本体への負荷を避けたい場合は別デーモンで常時接続と RTP を管理し、MQTT と RTSP で HA に渡す。
