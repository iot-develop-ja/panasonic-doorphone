# Panasonic ドアホン — Home Assistant 連携

Panasonic「ドアホンコネクト」対応の親機をHome Assistantから使うための非公式インテグレーションです（VL-MWD505で動作確認）。

## 機能

- 警戒モードの切り替え（解除 / 警戒(在宅) / 警戒(留守)）
- 現在の警戒モードの取得（親機や公式アプリで変更した内容も反映）
- 登録済みの窓・ドアセンサーの開閉状態
- ローカルポーリング（30秒）。設定後はクラウド通信は不要です。

## エンティティ

| エンティティ | 種類 | 説明 |
|---|---|---|
| `alarm_control_panel.panasonic_doorphone` | アラームコントロールパネル | 警戒モード。コード入力は不要 |
| `binary_sensor.<センサー名>` | バイナリセンサー（開閉） | 登録済みの窓・ドアセンサーごとに1つ |
| `sensor.panasonic_doorphone_last_sensor_alert` | センサー（時刻・診断） | 窓・ドアセンサーが最後に警戒検知した時刻 |
| `sensor.panasonic_doorphone_last_sensor_link_lost` | センサー（時刻・診断） | センサーが親機との通信を最後に失った時刻 |

## 必要なもの

- Home Assistant 2024.11.0 以降
- Home Assistantと同じネットワークにある親機
- 親機に登録済みのWi-Fi子機のデバイスID

このインテグレーションからの子機登録にはまだ対応していません。現時点ではデバイスIDを手動で入力します。

> **デバイスIDは秘密情報です。** 親機は、登録済みのデバイスIDを含むLAN内のリクエストを、ほかの認証なしで受け付けます。IDを知っているネットワーク内の人は警戒モードを変更できます。IDを公開しないでください。親機はインターネットに公開しないでください。

## インストール

### HACS（カスタムリポジトリ）

1. HACS → 統合 → 右上の ⋮ → カスタムリポジトリ
2. `https://github.com/iot-develop-ja/panasonic-doorphone` をカテゴリ **Integration** で追加
3. **Panasonic Doorphone** をダウンロードしてHome Assistantを再起動
4. 設定 → デバイスとサービス → 統合を追加 → **Panasonic Doorphone**

## 例: 外出したら警戒(留守)にする

在宅フラグ（例: `input_boolean.home_presence`、ON=在宅 / OFF=外出）に合わせて切り替える自動化です。

```yaml
alias: ドアホンの警戒モードを在宅フラグに合わせる
mode: restart
triggers:
  - trigger: state
    entity_id: input_boolean.home_presence
    to: "off"
    id: away
  - trigger: state
    entity_id: input_boolean.home_presence
    to: "on"
    id: home
actions:
  - choose:
      - conditions:
          - condition: trigger
            id: away
        sequence:
          - action: alarm_control_panel.alarm_arm_away
            target:
              entity_id: alarm_control_panel.panasonic_doorphone
      - conditions:
          - condition: trigger
            id: home
        sequence:
          - action: alarm_control_panel.alarm_disarm
            target:
              entity_id: alarm_control_panel.panasonic_doorphone
```

警戒(在宅)（`alarm_control_panel.alarm_arm_home`）も使えます。ご自身の自動化やダッシュボードから呼び出してください。

## 呼び鈴（任意）

クラウド認証値を設定すると、Panasonicのクラウドへ接続し続けて、次のエンティティを使えます。

| エンティティ | 種類 | 説明 |
|---|---|---|
| `event.panasonic_doorphone_doorbell` | イベント（呼び鈴） | 呼び鈴が鳴ると `ring` を発火します。自動化のトリガーに使えます。 |
| `binary_sensor.panasonic_doorphone_ringing` | バイナリセンサー | 呼び出し中はオン |
| `binary_sensor.panasonic_doorphone_cloud_connection` | バイナリセンサー（診断） | クラウド接続が生きているか |

```yaml
triggers:
  - trigger: event.received
    target:
      entity_id: event.panasonic_doorphone_doorbell
    options:
      event_type:
        - ring
```

- **値の入手:** 現時点では、この連携から子機を登録することができません。登録済みの子機（例: Androidの公式アプリ）から値を取り出します。`tools/viana_export_signature.py` が、アプリのデータのコピーから値を権限を絞ったファイルに書き出します。正式な登録機能は開発中です。
- **値は秘密です。** 持っている人は、その子機の登録を使えてしまいます。公開しないでください。
- **1つの登録は1つのクライアントだけ。** 同じ子機の登録を、公式アプリとHAで同時に使えません。アプリは閉じたままにしてください。
- 設定は 統合のページ → 再設定 → 「クラウド認証値」。空のままなら呼び鈴は無効です。

## 注意

- 親機は自己署名の証明書チェーンを使うため、入力したIPアドレスへの接続では証明書の検証を行いません。
- 警戒モードの切り替えに失敗した場合は最大3回リトライします。
- 警戒は親機側の猶予時間（動作確認した機種では60秒）が過ぎてから有効になります。
- Panasonicはこの通信仕様を公開していません。予告なく変わる可能性があります。

## 免責

本プロジェクトはPanasonicとは無関係です。自己責任でご利用ください。防犯の唯一の手段として頼らないでください。
