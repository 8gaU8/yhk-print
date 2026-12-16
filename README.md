# yhk-print

感熱プリンター`YHK-C304`で画像を印刷する、macOS用のコマンドです。USBとBluetoothに対応しています。

## インストール

[uv](https://docs.astral.sh/uv/)が必要です。

```sh
uv tool install ~/Desktop/yhk-print
```

## 使い方

```sh
yhk-print photo.jpg                        # USBがつながっていればUSB、なければBluetooth
yhk-print photo.jpg --via ble              # Bluetoothを指定（usbも指定可）
yhk-print photo.jpg --rotate 90            # 時計回りに90度回転
yhk-print qr.png --no-dither               # 文字やQRコード向けに、白黒をはっきり分ける
yhk-print photo.jpg --preview preview.png  # 印刷せず、仕上がりを画像で保存
```

- 画像は紙幅いっぱい（48mm）に拡大・縮小します。長さは縦横比で決まり、印刷前に表示します。
- HEICは読めません。`sips -s format png photo.heic --out photo.png`で変換してください。
- プリンターから「届いた」という返事がなければ、エラーで終わります。紙を確認し、反応しないときは電源を入れ直してください。
- YHK-で始まる名前のプリンターが近くに複数あると、Bluetoothでは最初に見つかったものに印刷します。

## 開発

```sh
uv run python -m unittest discover -s tests
```
