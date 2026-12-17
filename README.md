# yhk-print

感熱プリンター`YHK-C304`で画像を印刷する、macOSとLinux用のコマンドです。macOSではUSBとBluetooth、LinuxではUSBに対応しています。

## インストール（macOS）

[uv](https://docs.astral.sh/uv/)が必要です。

```sh
uv tool install git+https://github.com/8gaU8/yhk-print
```

## Raspberry Pi（Linux）

プリンターはUSBでPiにつなぎます。カーネルのプリンタードライバーが作る`/dev/usb/lp0`を使うので、必要なのはOSのPillowだけです。CUPSなど、プリンターを使うほかのソフトとは同時に使えません。

最初に一度だけ、Piで準備します。

```sh
ssh -t pi@pi.local 'sudo apt install -y python3-pil && sudo usermod -aG lp $USER && mkdir -p ~/yhk-print'
```

Macから配置します。更新するときも同じです。

```sh
scp -r src/yhk_print yhk-print.service pi@pi.local:yhk-print/
ssh -t pi@pi.local 'sudo cp ~/yhk-print/yhk-print.service /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl enable yhk-print && sudo systemctl restart yhk-print'
```

Piの上で直接印刷するときは、`python3 ~/yhk-print/yhk_print/__init__.py photo.jpg`を使います。オプションは下の「使い方」と同じです。

## HTTPで印刷

Piに配置すると、同じネットワークの機器から印刷できます。Macでは次のコマンドで同じAPIが動きます。

```sh
uv run yhk-print-server   # http://127.0.0.1:8001 。Ctrl-Cで終了
```

| | Raspberry Pi | Mac |
|---|---|---|
| URL | `http://pi.local:8000` | `http://127.0.0.1:8001` |
| 使える範囲 | 同じネットワークの機器 | そのMacの中だけ |
| 接続 | USB | USB。つながっていなければBluetooth |

待ち受けるアドレスとポートは`--host`と`--port`で変えられます。

### Macで自動的に起動する

ログインしたときに起動し、異常終了したら立ち上がり直します。

```sh
uv tool install .
cp com.yhk-print.server.plist ~/Library/LaunchAgents/
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.yhk-print.server.plist
```

LANやTailscaleのほかの機器からも使うには、コピーした設定の`yhk-print-server"`の後ろに` --host 0.0.0.0`を加えてから`bootstrap`します。Macがつながっているすべてのネットワークから、**認証なしで**印刷できるようになります。

コードを更新したら、入れ直して再起動します。

```sh
uv tool install --reinstall .
launchctl kickstart -k gui/$(id -u)/com.yhk-print.server
```

やめるときは、止めてから設定を消します。

```sh
launchctl bootout gui/$(id -u)/com.yhk-print.server
rm ~/Library/LaunchAgents/com.yhk-print.server.plist
```

記録は`~/Library/Logs/yhk-print-server.log`に残ります。

```sh
curl --data-binary @photo.jpg http://pi.local:8000/print
curl --data-binary @qr.png "http://pi.local:8000/print?rotate=90&dither=0"
curl http://pi.local:8000/status   # 印刷せず、電池の電圧を調べる
```

応答、エラー、上限、プログラムからの呼び出し方は[API.md](API.md)にあります。**認証はないので、Piでは同じネットワークにいる人は誰でも印刷できます。** ルーターのポート開放はしないでください。

## 使い方

```sh
yhk-print photo.jpg                        # USBがつながっていればUSB、なければBluetooth
yhk-print photo.jpg --via ble              # Bluetoothを指定（usbも指定可）
yhk-print photo.jpg --rotate 90            # 時計回りに90度回転
yhk-print qr.png --no-dither               # 文字やQRコード向けに、白黒をはっきり分ける
yhk-print photo.jpg --halftone 1           # 丸い網点で表現。数字は点の間隔（0.5〜5mm）
yhk-print photo.jpg --density 15           # 薄く印刷。0（最も薄い）〜31（最も濃い、既定）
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

## ライセンス

[MIT](LICENSE)
