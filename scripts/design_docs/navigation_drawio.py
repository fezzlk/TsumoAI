"""docs/tsumoai-mobile-navigation.drawio を作る。使い方: python3 <this> <出力先.drawio>
内容の正本は docs/tsumoai-mobile-navigation-spec.md。先に仕様を直してからここを直す。"""
import sys
from xml.sax.saxutils import quoteattr as q
C = dict(
    g="fillColor=#E8F5E9;strokeColor=#4F9A5A;fontColor=#214D28;",   # 利用者の画面
    p="fillColor=#F2EAFE;strokeColor=#8658C7;fontColor=#43256F;",   # 対局の画面
    b="fillColor=#E8F1FF;strokeColor=#3973C6;fontColor=#163A63;",   # Web・外部
    y="fillColor=#FFF4D6;strokeColor=#D89B24;fontColor=#6D4700;",   # 判断・確認
    n="fillColor=#F4F5F7;strokeColor=#7A828E;fontColor=#343A40;",   # 処理・終点
)
ADMIN = "dashed=1;strokeWidth=2;"
BOX = "rounded=1;whiteSpace=wrap;html=1;align=center;verticalAlign=middle;fontFamily=Helvetica;spacing=6;"
TXT = "text;html=1;strokeColor=none;fillColor=none;align=left;verticalAlign=middle;whiteSpace=wrap;fontFamily=Helvetica;"
EDGE = ("edgeStyle=orthogonalEdgeStyle;rounded=1;orthogonalLoop=1;jettySize=auto;html=1;endArrow=block;endFill=1;"
        "strokeWidth=2;strokeColor=#52606D;exitPerimeter=1;entryPerimeter=1;")


class Page:
    def __init__(s, pid, name, title, sub, h=950, w=1600):
        s.id, s.name, s.h, s.w, s.cells, s.g = pid, name, h, w, [], {}
        s.text("t", title, 40, 18, 760, 40, 27, True)
        s.text("s", sub, 40, 62, 1500, 30, 14)
        x = w - 40 - 5 * 138
        for k, (c, label) in enumerate((("g", "利用者の画面"), ("p", "対局の画面"), ("b", "Web・外部"), ("y", "確認・判断"), ("n", "処理・終点"))):
            s.box(f"l{c}", label, x + k * 138, 22, 130, 32, c, 12)

    def _v(s, i, val, style, x, y, w, h):
        s.g[i] = (x, y, w, h)
        s.cells.append(f'<mxCell id="{s.id}-{i}" value={q(val)} style="{style}" vertex="1" parent="{s.id}-r1">'
                       f'<mxGeometry x="{x}" y="{y}" width="{w}" height="{h}" as="geometry" /></mxCell>')

    def text(s, i, val, x, y, w, h, size=14, bold=False):
        s._v(i, val, TXT + f"fontSize={size};" + ("fontStyle=1;" if bold else ""), x, y, w, h)

    def box(s, i, val, x, y, w, h, c="g", size=14, extra=""):
        s._v(i, val, C[c] + BOX + f"fontSize={size};" + extra, x, y, w, h)

    def lane(s, i, val, x, y, w, h, c="g", extra=""):
        assert "lane" in i  # 検証スクリプトは id の lane で枠を見分ける
        s._v(i, val, C[c] + "rounded=1;arcSize=4;whiteSpace=wrap;html=1;align=left;verticalAlign=top;fontSize=15;fontStyle=1;"
             "fontFamily=Helvetica;spacingTop=6;spacingLeft=12;opacity=45;container=0;" + extra, x, y, w, h)

    def bus(s, i, x, y, h):
        s._v(i, "", "fillColor=#52606D;strokeColor=#52606D;rounded=0;html=1;", x, y, 6, h)

    def right(s, a, b, y=None, dash=False):
        """a の右辺から b の左辺へ水平線。y 省略時は b の中央。"""
        ax, ay, aw, ah = s.g[a]; bx, by, bw, bh = s.g[b]
        y = by + bh / 2 if y is None else y
        s._e(a, b, 1, (y - ay) / ah, 0, (y - by) / bh, dash)

    def down(s, a, b, x=None, dash=False):
        ax, ay, aw, ah = s.g[a]; bx, by, bw, bh = s.g[b]
        x = bx + bw / 2 if x is None else x
        s._e(a, b, (x - ax) / aw, 1, (x - bx) / bw, 0, dash)

    def _e(s, a, b, ex, ey, nx, ny, dash):
        for v in (ex, ey, nx, ny):
            assert -1e-9 <= v <= 1 + 1e-9, (s.id, a, b, ex, ey, nx, ny)
        st = EDGE + f"exitX={ex:.8f};exitY={ey:.8f};entryX={nx:.8f};entryY={ny:.8f};" + ("dashed=1;" if dash else "")
        s.cells.append(f'<mxCell id="{s.id}-e-{a}-{b}" value="" style="{st}" edge="1" parent="{s.id}-r1" source="{s.id}-{a}" '
                       f'target="{s.id}-{b}"><mxGeometry relative="1" as="geometry" /></mxCell>')

    def xml(s):
        return (f'<diagram id="{s.id}" name={q(s.name)}><mxGraphModel dx="{s.w}" dy="{s.h}" grid="1" gridSize="10" guides="1" '
                f'tooltips="1" connect="1" arrows="1" fold="1" page="1" pageScale="1" pageWidth="{s.w}" pageHeight="{s.h}" math="0" '
                f'shadow="0"><root><mxCell id="{s.id}-r0" /><mxCell id="{s.id}-r1" parent="{s.id}-r0" />'
                + "".join(s.cells) + "</root></mxGraphModel></diagram>")


def t(i, name, sub=""):
    return f"<b>{i} {name}</b>" + (f"<br><font style='font-size:12px'>{sub}</font>" if sub else "")


pages = []

# 01 ------------------------------------------------------------------
p = Page("p1", "01_利用目的から見る全体導線", "TsumoAI 画面遷移の全体", "ホームから5つの入口に分かれる。すべて実装済み。破線の枠は管理者だけが使える。", 960)
p.box("start", "起動", 40, 485, 90, 50, "n")
p.box("home", t("M01", "ホーム", "目的を最初に選ぶ"), 180, 455, 210, 110, "g", 16)
p.right("start", "home")
p.bus("bus", 430, 110, 810)
p.right("home", "bus", 510)
L = [("a", "手牌を1回だけ確認する", 110, "g", ""), ("b", "対局を通して使う", 275, "p", ""), ("c", "過去の結果を見る", 440, "g", ""),
     ("d", "設定・サポート", 605, "g", ""), ("e", "学習データを作る（管理者）", 770, "n", ADMIN)]
for i, label, y, c, ex in L:
    p.lane("lane-" + i, label, 480, y, 1080, 150, c, ex)
    p.right("bus", "lane-" + i, y + 90)
def row(ids, y, x0=500, w=190, gap=50):
    for k, (i, val, c) in enumerate(ids):
        p.box(i, val, x0 + k * (w + gap), y + 50, w, 80, c)
        if k: p.right(ids[k - 1][0], i)
row([("a1", t("M02", "撮影", "点数／待ち／何切る／鳴き"), "g"), ("a2", t("M03", "認識中"), "g"), ("a3", t("M04", "認識確認・結果", "確かめて「実行」"), "g"), ("a4", t("M14", "AIチャット", "何切る・鳴き"), "g")], 110, w=220, gap=50)
row([("b1", t("M05", "対局ホーム", "和了した席を選ぶ"), "p"), ("b2", t("M02", "撮影", "3人麻雀は先にM07"), "p"), ("b3", t("M06a〜c", "条件入力", "認識と並行"), "p"), ("b4", t("M06d", "結果", "局を進めてM05へ"), "p")], 275, w=220, gap=50)
row([("c1", t("M08", "利用履歴"), "g"), ("c2", t("M09", "履歴詳細"), "g"), ("c3", t("M14", "AIチャット", "会話を続ける"), "g")], 440, w=220, gap=50)
row([("d1", t("M10", "設定"), "g"), ("d2", "<b>M11 麻雀ルール</b><br><b>M12 AI利用状況</b><br><b>M13 ヘルプ</b>", "g")], 605, w=220, gap=50)
p.box("d3", t("M20", "開発者設定", "管理者だけ"), 1040, 655, 220, 80, "n", 14, ADMIN)
p.box("d4", t("W04・W05", "規約、問い合わせ", "設定から外部ブラウザで開く"), 1310, 655, 220, 80, "b")
row([("e1", t("M22", "学習データ作成", "M20で表示をONにした時"), "n")], 770, w=220)
p.text("dn", "M20 と W04・W05 も設定（M10）から開く。詳しくは05ページ。", 1040, 612, 490, 34, 12)
pages.append(p)

# 02 ------------------------------------------------------------------
p = Page("p2", "02_単発確認の共通撮影と目的別結果", "手牌を撮影して確認する", "4つの目的で撮影と確認は共通。読み取りを確かめて「実行」を押すと結果が出る。", 900)
p.box("m1", t("M01", "ホーム", "目的を選ぶ"), 40, 290, 180, 100)
p.box("m2", t("M02", "撮影", "槓子の数を選んで撮影"), 280, 290, 190, 100)
p.box("m3", t("M03", "認識中", "位置検出と牌の識別"), 530, 290, 190, 100, "n")
p.box("m4", t("M04", "認識確認", "牌・枠・枚数・条件を確かめる"), 780, 290, 210, 100)
p.box("run", "<b>実行</b><br><font style='font-size:12px'>利用者が押す</font>", 1050, 300, 120, 80, "y")
for a, b in (("m1", "m2"), ("m2", "m3"), ("m3", "m4"), ("m4", "run")): p.right(a, b)
p.lane("lane-res", "結果（M04の下半分）", 1230, 110, 330, 460)
for k, (i, n, d) in enumerate((("a", "点数", "ツモとロンの両方を表示"), ("b", "待ち", "待ち牌、または有効牌と向聴数"), ("c", "何切る", "牌効率の上位3候補"), ("d", "鳴き", "推奨／条件付き／見送り"))):
    p.box("r" + i, t("M04" + i, n, d), 1255, 155 + k * 102, 280, 84)
p.right("run", "lane-res")
p.box("err", "<b>カメラが使えない時</b><br><font style='font-size:12px'>理由を表示。カメラがあれば再試行<br>ブラウザ版は写真を読み込む</font>", 245, 480, 260, 90, "y")
p.down("m2", "err", 375, True)
p.lane("lane-fix", "違うところを直す（終わるとM04へ戻る）", 260, 650, 900, 190)
for k, (i, val, c) in enumerate((("f1", t("M15", "枠を補正", "枠の追加・補正・削除"), "g"), ("f2", t("M16", "認識範囲を調整", "範囲を決めて再検出"), "g"), ("f3", "<b>ダイアログ</b><br><font style='font-size:12px'>牌、副露、和了牌、条件</font>", "y"), ("f4", "<b>枚数が合わない時</b><br><font style='font-size:12px'>1枚違い: 外す／足す／槓子<br>2枚以上: 直すか撮り直す</font>", "y"))):
    p.box(i, val, 280 + k * 218, 705, 205, 100, c)
p.down("m4", "lane-fix", 885)
p.lane("lane-next", "結果の後", 1230, 650, 330, 190, "n")
p.text("nt", "・AIに質問 → M14（何切る・鳴き）<br>・同じ牌で別の確認 → M04<br>・戻る → M02 撮影<br>・ホーム → 開いた元の画面", 1250, 690, 295, 130, 14)
p.down("lane-res", "lane-next", 1395)
pages.append(p)

# 03 ------------------------------------------------------------------
p = Page("p3", "03_対局セッション_和了した1局", "対局で和了した1局を処理する", "認識を待つ間に条件を入力する。局が進むのは「この結果で局終了」を押した時だけ。", 900)
p.box("m5", t("M05", "対局ホーム", "和了した席を<br>タップ"), 40, 290, 140, 110, "p")
p.box("m7", t("M07", "北抜き回数", "3人麻雀だけ"), 220, 290, 140, 110, "p")
p.box("m2", t("M02", "撮影"), 400, 290, 130, 110, "p")
p.bus("fork", 570, 130, 430)
p.right("m5", "m7"); p.right("m7", "m2"); p.right("m2", "fork", 345)
p.lane("lane-dev", "端末の処理", 610, 130, 540, 170, "n")
p.box("d1", "位置検出", 635, 190, 220, 80, "n"); p.box("d2", "牌の識別", 905, 190, 220, 80, "n")
p.lane("lane-usr", "利用者の入力", 610, 370, 540, 190, "p")
p.box("u1", t("M06a", "立直", "はい／いいえ"), 630, 430, 145, 100, "p")
p.box("u2", t("M06b", "表ドラ", "登録済みなら<br>飛ばす"), 807, 430, 145, 100, "p")
p.box("u3", t("M06c", "裏ドラ", "立直の時だけ"), 984, 430, 145, 100, "p")
p.right("fork", "lane-dev", 230); p.right("fork", "lane-usr", 480)
p.right("d1", "d2"); p.right("u1", "u2"); p.right("u2", "u3")
p.bus("join", 1190, 130, 430)
p.right("lane-dev", "join", 230); p.right("lane-usr", "join", 480)
p.box("ok", t("M06d", "認識確認", "両方が終わると開く。牌と条件を直せる"), 1240, 295, 310, 100, "p")
p.right("join", "ok")
p.box("run", "<b>実行</b>（利用者が押す）", 1290, 440, 210, 60, "y")
p.box("score", t("M06d", "点数の結果", "ツモとロンの両方。和了者も直せる"), 1240, 545, 310, 90, "p")
p.box("fin", "<b>この結果で局終了</b>（利用者が押す）", 1260, 680, 270, 60, "y")
p.box("end", t("M05", "対局ホームへ戻る", "局・親・本場を更新"), 1240, 785, 310, 80, "n")
for a, b in (("ok", "run"), ("run", "score"), ("score", "fin"), ("fin", "end")): p.down(a, b)
p.lane("lane-note", "途中で戻る時", 40, 640, 1110, 150, "n")
p.text("nt", "・撮り直す（M06a、結果の「戻る」）→ M02。入力した条件は残る<br>・一つ前（M06b、M06c）→ 前の質問<br>・ホーム → M05。局は進まない", 60, 680, 1060, 95, 14)
pages.append(p)

# 04 ------------------------------------------------------------------
p = Page("p4", "04_対局ホームの補助操作", "対局ホームの補助操作", "和了の処理以外の操作で、局がどう変わり、どこへ戻るか。", 860)
p.box("m5", t("M05", "対局ホーム"), 40, 410, 200, 110, "p", 16)
p.bus("bus", 290, 120, 690)
p.right("m5", "bus", 465)
R = [("q", "<b>点数／待ち／何切る／鳴き</b>", t("M02〜M04", "撮影・結果", "局とドラを引き継ぐ。3人麻雀の点数は先にM07"), "p", "<b>M05へ戻る</b><br>局は進まない"),
     ("d", "<b>流局</b>", "<b>親は継続しますか？</b><br>親継続／親交代（×なら何も変えない）", "y", "<b>M05のまま</b><br>どちらも本場+1。親交代なら次の局へ"),
     ("u", "<b>1局戻す</b>", "直前の局の状態を読み戻す", "n", "<b>M05のまま</b><br>局・親・本場・ドラが戻る"),
     ("h", "<b>ホーム（左上）</b>", "対局を残したまま離れる", "n", "<b>M01 ホーム</b><br>「対局ホームへ」で再開できる"),
     ("x", "<b>対局を終了</b>", "<b>対局を終了しますか？</b><br>対局を続ける／対局を終了", "y", "<b>M01 ホーム</b><br>局の状態は消え、計算結果は履歴に残る")]
for k, (i, a, b, c, e) in enumerate(R):
    y = 120 + k * 145
    p.box(i + "1", a, 350, y, 280, 110, "p"); p.box(i + "2", b, 710, y, 380, 110, c); p.box(i + "3", e, 1170, y, 380, 110, "n")
    p.right("bus", i + "1"); p.right(i + "1", i + "2"); p.right(i + "2", i + "3")
pages.append(p)

# 05 ------------------------------------------------------------------
p = Page("p5", "05_履歴ログイン設定と管理導線", "履歴・設定・管理者向けの画面", "履歴はログインなしでも端末の分を見られる。破線の枠は管理者の権限を確認できた時だけ表示する。", 980)
p.box("home", t("M01", "ホーム"), 40, 300, 160, 100, "g", 16)
p.bus("bus", 240, 120, 490)
p.right("home", "bus", 350)
p.box("m8", t("M08", "利用履歴", "ログイン中は自動で同期"), 290, 125, 220, 90)
p.box("m9", t("M09", "履歴詳細"), 580, 125, 220, 90)
p.box("m14", t("M14", "AIチャット", "送信はログインが必要"), 870, 125, 240, 90)
p.right("bus", "m8"); p.right("m8", "m9"); p.right("m9", "m14")
p.box("m10", t("M10", "設定"), 290, 515, 220, 90, "g", 16)
p.right("bus", "m10")
p.bus("bus2", 550, 260, 640)
p.right("m10", "bus2", 560)
def lane3(i, label, y, items, c, ex=""):
    i = "lane-" + i
    p.lane(i, label, 600, y, 950, 130, c, ex)
    for k, (j, v, cc) in enumerate(items): p.box(j, v, 620 + k * 308, y + 40, 294, 74, cc)
    p.right("bus2", i)
lane3("la", "アプリ内の画面", 260, [("m11", t("M11", "麻雀ルール", "次の対局から適用"), "g"), ("m12", t("M12", "AI利用状況"), "g"), ("m13", t("M13", "使い方・ヘルプ", "解決しない時はW05へ"), "g")], "g")
lane3("lb", "外部ブラウザで開く", 410, [("w4", t("W04", "利用規約・ポリシー"), "b"), ("w5", t("W05", "問い合わせ"), "b")], "b")
lane3("lc", "この画面で行う操作", 560, [("k1", "<b>ログイン／ログアウト</b>", "n"), ("k2", "<b>利用履歴を削除</b><br><font style='font-size:12px'>確認してから実行</font>", "y"), ("k3", "<b>アカウントを削除</b><br><font style='font-size:12px'>確認してから実行</font>", "y")], "n")
p.lane("lane-ld", "管理者だけ", 600, 710, 950, 240, "n", ADMIN)
p.box("m20", t("M20", "開発者設定", "ログ送信、診断記録の切り替え"), 620, 790, 250, 100, "n")
p.right("bus2", "lane-ld", 840)
p.bus("bus3", 920, 730, 205)
p.right("m20", "bus3", 840)
for k, (j, v, c) in enumerate((("m21", t("M21", "AIテンプレート管理"), "n"), ("m22", t("M22", "学習データ作成", "表示をONにするとM01に入口が出る"), "n"), ("w6", t("W06", "管理画面", "「Web管理ダッシュボードを開く」"), "b"))):
    p.box(j, v, 980, 728 + k * 72, 540, 60, c); p.right("bus3", j, dash=j == "m22")
pages.append(p)

# 06 ------------------------------------------------------------------
p = Page("p6", "06_Webページ", "Webページと入口", "ブラウザで開けるページと、アプリからの入口。管理画面は、アプリの開発者設定かURLの直接入力で開く。", 880)
p.box("br", "ブラウザで / を開く", 40, 130, 220, 70, "n")
p.box("w1", t("W01", "トップ", "/"), 330, 130, 230, 170, "b", 16)
p.right("br", "w1", 165)
p.bus("b1", 610, 120, 260)
p.right("w1", "b1", 215)
p.box("w3", t("W03", "ブラウザ版アプリ", "/app/"), 670, 120, 360, 80, "b"); p.box("w2", t("W02", "点数算出UI", "/score-ui"), 670, 225, 360, 80, "b")
p.box("w4", t("W04", "規約・ポリシー・アカウント削除案内", "/terms　/privacy　/account-deletion"), 670, 335, 360, 100, "b")
p.right("b1", "w3"); p.right("b1", "w2"); p.right("b1", "w4", 362)
p.box("w3n", "アプリと同じ画面。撮影の代わりに写真を読み込む", 1110, 120, 440, 80, "n")
p.right("w3", "w3n")
p.box("app", "<b>M10 設定</b>、<b>M13 使い方・ヘルプ</b>", 40, 440, 520, 80, "g")
p.bus("b2", 610, 395, 155)
p.right("app", "b2", 480); p.right("b2", "w4", 412)
p.box("w5", t("W05", "問い合わせ", "/contact"), 670, 465, 360, 80, "b"); p.right("b2", "w5")
p.box("w5n", "問い合わせフォームへ転送<br>未設定ならGitHubのIssuesへ転送", 1110, 465, 440, 80, "n"); p.right("w5", "w5n")
p.box("url", "URLを直接開く", 40, 690, 220, 80, "n"); p.box("m20", t("M20", "開発者設定", "管理者だけ"), 40, 600, 220, 70, "n", 14, ADMIN)
p.bus("b3", 610, 665, 165); p.right("url", "b3", 730)
p.box("w6", t("W06", "管理画面", "/training-data"), 670, 630, 250, 90, "b", 14, ADMIN)
p.box("w7", t("W07", "点数データセット", "/score-dataset"), 670, 750, 250, 80, "b")
p.right("m20", "w6", 645); p.right("b3", "w6", 695); p.right("b3", "w7")
p.box("auth", "<b>ログインと<br>管理者の確認</b><br><font style='font-size:12px'>権限がなければ表示しない</font>", 970, 625, 220, 100, "y")
p.box("adm", "<b>1ページにまとめて表示</b><br><font style='font-size:12px'>データ概要、モデル運用（再学習）、<br>精度と分布、学習データの訂正・削除</font>", 1240, 620, 310, 110, "b", 14, ADMIN)
p.right("w6", "auth"); p.right("auth", "adm")
pages.append(p)

open(sys.argv[1], "w", encoding="utf-8").write("<?xml version='1.0' encoding='utf-8'?>\n" '<mxfile host="app.diagrams.net" modified="2026-12-26T00:00:00+09:00" version="24.7.17" type="device">' + "".join(x.xml() for x in pages) + "</mxfile>\n")
