# HTTP API

`YHK-C304`で画像を印刷するためのAPIです。Raspberry PiでもMacでも同じように使えます。起動の方法は[README](../../README.md)にあります。

| 動かす場所 | URL | 使える範囲 |
|---|---|---|
| Raspberry Pi | `http://pi.local:8000` | 同じネットワークの機器 |
| Mac | `http://127.0.0.1:8001` | そのMacの中だけ（`--host 0.0.0.0`で広げられる） |

このページの例はPiのURLで書いています。

| | 内容 |
|---|---|
| [`POST /print`](#post-print) | 画像を印刷する |
| [`GET /status`](#get-status) | 印刷せず、プリンターの応答と電池の電圧を調べる |
| [`GET /docs`](#get-docs) | このページをMarkdownで返す |

**認証はありません。** Piでは、同じネットワークにいる人は誰でも印刷できます。ルーターのポート開放はしないでください。

## POST /print

画像ファイルの中身を、そのままリクエストの本文として送ります。フォーム形式（`multipart/form-data`、curlの`-F`）には対応していません。

```sh
curl --data-binary @photo.jpg http://pi.local:8000/print
curl --data-binary @qr.png "http://pi.local:8000/print?rotate=90&dither=0"
```

### パラメーター

URLに付けます。すべて省略できます。これ以外の名前や値を付けると400を返します。

| 名前 | 値 | 既定 | 内容 |
|---|---|---|---|
| `rotate` | `0`、`90`、`180`、`270` | `0` | 時計回りの回転 |
| `dither` | `0`、`1` | `1` | `1`は濃淡を点で表現する（写真向け）。`0`は白黒をはっきり分ける（文字、QRコード向け） |
| `halftone` | `0.5`〜`5` | なし | 濃淡を、大きさの変わる丸い網点で表現する。値は点の間隔（mm）で、`1`前後が目安。`dither=0`とは一緒に使えない |
| `density` | `0`〜`31` | `31` | 印刷の濃さ。`0`が最も薄く、`31`が最も濃い。`32`以上は効かないので受け付けない |

### 画像

- PNG、JPEG、GIF、BMP、WebP、TIFFを送れます。HEICは送れません。`Content-Type`は見ていません。
- 紙幅いっぱい（48mm、384ドット）に拡大・縮小します。長さは縦横比で決まります。384ドット幅の画像は、そのままの大きさで印刷します。
- 写真の向きの情報（EXIF）に従います。透明な部分は白になります。

| 上限 | |
|---|---|
| ファイルの大きさ | 20,000,000バイト |
| 画素数 | 2,500万画素 |
| 印刷の長さ | 1,000mm |

### 応答

印刷が終わってから返します。

```json
{"printed": true, "length_mm": 30, "voltage": 4.18}
```

| 名前 | 内容 |
|---|---|
| `printed` | 常に`true`。プリンターが、すべてのデータを処理したと返事をした |
| `length_mm` | 画像の長さ（mm）。前後の余白は含まない |
| `voltage` | 印刷後の電池の電圧（V） |

- **時間がかかります。** 印刷は1秒に約6mmなので、100mmなら20秒ほどです。MacからBluetoothで印刷するときは、さらに数秒かかります。呼び出す側のタイムアウトは長めにしてください。
- 同時に送ると、1件ずつ印刷します。待っている間も応答は返りません。
- 途中で接続を切っても、受け取り終えた画像の印刷は止まりません。

## GET /status

紙を出さずに、プリンターへ問い合わせます。印刷中は、終わるまで待ってから返します。

```sh
curl http://pi.local:8000/status
```

```json
{"voltage": 4.18}
```

残量（%）は分かりません。プリンターが返すのは電圧だけで、USBでつないでいる間は高めに出ることがあります。

## GET /docs

このページを`text/markdown`で返します。プリンターには問い合わせません。

```sh
curl http://pi.local:8000/docs
```

## エラー

理由を`error`に入れて返します。文章は変わることがあるので、プログラムではステータスコードで判断してください。

```json
{"error": "no YHK-C304 is connected by USB"}
```

| コード | 意味 | 紙 |
|---|---|---|
| 400 | 画像を読めない、画素数や長さが上限を超えている、パラメーターが正しくない | 出ない |
| 403 | `Origin`ヘッダーが付いている（Webページからの送信） | 出ない |
| 404 | パスかメソッドが違う | 出ない |
| 411 | `Content-Length`がない | 出ない |
| 413 | 本文が空か、大きすぎる | 出ない |
| 503 | プリンターがつながっていない、返事がない | **途中まで出ていることがある** |

- 503のあとに同じ画像を送ると、最初から印刷し直します。自動で再送する場合は、紙の無駄に注意してください。
- 返事がないという503が続くときは、紙を確認し、プリンターの電源を入れ直してください。
- `GET`と`POST`以外のメソッドには501を返します。この応答だけはJSONではなくHTMLです。
- ほかのWebサイトから勝手に印刷されないよう、ブラウザのページからの送信は断ります。

## プログラムからの例

Python（標準ライブラリだけ）:

```python
import json
import urllib.error
import urllib.request
from pathlib import Path

request = urllib.request.Request("http://pi.local:8000/print", data=Path("photo.jpg").read_bytes())
try:
    with urllib.request.urlopen(request, timeout=300) as response:
        print(json.load(response))
except urllib.error.HTTPError as error:
    print(error.code, json.load(error)["error"])
```

Node.js:

```js
import { readFile } from 'node:fs/promises';

const response = await fetch('http://pi.local:8000/print?dither=0', {
  method: 'POST',
  body: await readFile('qr.png'),
});
console.log(response.status, await response.json());
```
