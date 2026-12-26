# 画面設計書の画像と画面遷移図を作り直す

`docs/screens/` の画像は、本物のコードを見本のデータで動かして撮ります。画面を変えたら、同じPRで作り直してください。

```bash
scripts/design_docs/generate.sh
```

必要なもの:

- macOS（日本語の表示に、付属のフォントを使う）
- Docker
- Flutter 3.41.4
- Pillow、Playwright と、その Chromium が入った Python。venv に入れた場合は、`PYTHON=<venv>/bin/python scripts/design_docs/generate.sh` のように指定する

点数計算は、APIキーを渡さずに手元で起動したサーバーで行うので、有料のAIは呼ばれません。撮影のためのコードの変更は、アプリの複製にだけ加えます。見た目が変わらない画像は書き換えません。

| 直したいもの | ファイル |
|---|---|
| 画面の説明 | `docs/tsumoai-screen-layout-spec.md` |
| 画面の移り変わり | `docs/tsumoai-mobile-navigation-spec.md` を先に直し、`navigation_drawio.py` を合わせる |
| 撮るアプリの画面 | `capture_extra_test.dart`、`mobile/test/screenshots/capture_test.dart` |
| 撮るWebページ | `web_shots.py` |
| 画像の名前・切り詰め方 | `export.py` |
| 撮影のためのアプリの変更 | `app_for_capture.patch` |

画面に影響しない変更なら、作り直す代わりに、コミットメッセージに理由を書きます。

```
Design-Docs: none（内部の整理だけで、画面は変わらない）
```
