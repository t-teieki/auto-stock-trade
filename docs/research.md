# 調査メモ: 少額（3万円）スイングトレードの前提条件と戦略候補

- 調査日: 2026-12-05（料金・制度は変わりうる。実際に取引する前に必ず公式ページで確認する）
- 目的: 検証ループ（仮説 → 実装 → バックテスト → 分析 → 改善）に入る前に、コスト・約定ルール・税金・API・戦略候補を整理する
- 出典は各節の末尾と「8. 出典一覧」に載せた。公式ページで確認できなかったことは **未確認** と書いた

---

## 0. 先に結論（要点）

1. **取引コストは証券会社で大きく違う。**
   - PayPay証券: 日本株は往復 **1.0%**、米国株は往復 **約1.8%**（日本の昼間に発注した場合。為替手数料を含む）
   - SBI証券: 日本株は **0円**（1株から買える「S株」も無料）。米国株は特定口座なら往復 **約1.0%**、**NISA 口座なら0円**
   - → 1回の値動きの小さい逆張りなどは、PayPay ではほぼ確実にコストに負ける。SBI の日本株ならコストの壁はほぼない
2. **約定のタイミングも違う。** SBI の S株は1日3回の決まった時刻（寄付・後場の寄付・大引け）にだけ約定する。PayPay は取引時間中ならその場で約定する（時間外の注文は予約注文になり、次の取引開始直後の株価で約定）
3. **3万円の壁。** SBI は1株単位なので、米国株は3万円（約190ドル）では買えない銘柄が多い。PayPay は金額指定で端数まで買える
4. **NISA は少額のスイングトレードと相性が悪くない。** 成長投資枠は年240万円。売っても同じ年は枠が戻らないが、資金3万円なら年に約80回分の買付ができる。利益は非課税。ただし損失は他の利益と相殺できない
5. **個人向けの株式の発注 API は、PayPay証券・SBI証券ともに確認できない**（SBI には先物・オプション用の API だけがある）。自動売買にするなら、API のある別の証券会社が必要
6. **前回までの検証（2026-11-28〜30）では、ETF を持ち続けるより良い戦略は見つかっていない**（D-24〜D-33。「6. これまでの検証で分かっていること」）。今回は前提（資金3万円・NISA・最大損失20%・ウォークフォワード）を変えて、改めて検証する
7. **検証ループの結果（2026-12-05 追記）**: 12ループで、検証期間と最終テストの両方に合格した戦略はなかった（D-37）。詳しくは `docs/backtests/2026-12-05_strategy-loop.md` と `experiments/log.md`

---

## 1. PayPay証券

### 1.1 日本株（国内株式・国内 ETF）
| 項目 | 内容 | 出典 |
|---|---|---|
| コストの方式 | 手数料はなく、**基準価格にスプレッド（手数料相当額）を上乗せ・差し引き** した価格で売買する | [取引コスト][pp-cost]、[取引ルール][pp-jp-rule] |
| スプレッド | 東証の立会時間内は **基準価格の0.5%**（往復1.0%） | 同上 |
| 取引できる時間 | 9:00〜11:29、12:30〜15:24（東証の開場日）。その場で約定する（PayPay証券が相手になる「相対取引」） | [取引ルール][pp-jp-rule] |
| 基準価格 | 東証の気配の基準値をもとに、PayPay証券が算出する。リアルタイムかどうかの明記はない | 同上 |
| 時間外の注文 | **予約注文**（PayPay証券アプリのみ）。受付は 16:00〜翌営業日 8:59 と 11:30〜12:29。**9:00:10 以降（または 12:30:10 以降）の直近の株価にスプレッドを加減** して約定する。1,000円以上1円単位の金額指定 | [予約注文][pp-jp-reserve] |
| 最低金額 | 100円から（トップページの表記）。予約注文は1,000円から | [トップ][pp-top]、[予約注文][pp-jp-reserve] |
| 指値注文 | 公式ページでは見つからない（できない可能性が高い。第三者の比較記事も「指値・成行はない」としている） | [比較記事][soico] |
| NISA | **スプレッドは課税口座と同じ** | [取引コスト][pp-cost] |

- メモ: ROADMAP には「立会時間外 1.0%」とあったが、今回読んだ公式ページには立会時間外の料率の記載がなく、時間外の注文は予約注文として立会時間内（0.5%）に約定する仕組みだった。**バックテストでは「終値で判定 → 翌営業日の寄付き直後に 0.5% で約定」と置く**

### 1.2 米国株・米国 ETF
| 項目 | 内容 | 出典 |
|---|---|---|
| スプレッド | 米国市場の取引時間（日本時間 23:30〜6:00、夏時間は 22:30〜5:00）は **0.5%**、それ以外（予約注文を含む）は **0.7%** | [米国株の取引ルール][pp-us-rule]、[取引コスト][pp-cost] |
| 為替のコスト | 円とドルの交換に **1ドルあたり35銭**（買いは加算、売りは減算）。1ドル155円なら片道約0.23% | 同上 |
| 取引できる時間 | 原則24時間365日（毎日 日本時間10:00〜10:30ごろ、夏時間は9:00〜9:30ごろは停止） | [米国株の取引ルール][pp-us-rule]、[24時間取引の記事][pp-24h] |
| 時間外の約定価格 | 注文と同時に約定。基準価格は「直近の気配値または市場価格」を参考に算出。予約注文は、米国の開場日の日本時間0:00以降に最初に取得した株価と為替で、0.70% のスプレッドで約定 | [米国株の取引ルール][pp-us-rule] |
| 最低金額 | 100円から1円単位（PayPay証券アプリでは条件によって1,000円から） | [100円から買える記事][pp-100yen] |
| NISA | スプレッド・為替コストは課税口座と同じ | [取引コスト][pp-cost] |

- **往復コスト**: 日本の昼間に発注すると 0.7%×2 + 為替0.23%×2 ≒ **1.85%**。米国の取引時間中に発注しても 0.5%×2 + 0.23%×2 ≒ **1.45%**
- 2026-12-07 から Nasdaq が平日23時間取引を始める予定（[PayPay証券の記事][pp-24h]）。時間外の基準価格の決まり方が変わる可能性がある

### 1.3 発注 API・自動売買の規約
- 個人向けの発注 API は、公式サイトで見つからない
- 取引ツール利用規約（2024年7月版）では、ソフトウェアの複製・加工・再利用、第三者への提供を禁止し、株価情報などの「転用、販売及び蓄積」を禁止している（[取引ツール利用規約][pp-terms]）。自動売買を明示的に禁じる条文は読んだ範囲になかったが、アプリを自動で操作するのはこの規約に触れるおそれがある
- 約款・規程集（[約款・規程][pp-regulation]）の本文は未確認
- → **PayPay証券は「通知を見て人が発注する」使い方に限る**（D-01 のとおり）

---

## 2. SBI証券

### 2.1 日本株
| 項目 | 内容 | 出典 |
|---|---|---|
| 売買手数料 | **0円**（「ゼロ革命」）。S株（単元未満株）を含む現物・信用が対象。条件は、インターネットコースでのネット取引と、取引報告書などの電子交付 | [ゼロ革命][sbi-zero] |
| S株（単元未満株） | **1株から** 買える。東証の3,800銘柄超（2025-03-28 時点）。成行のみ | [NISA の取扱商品][sbi-nisa-lineup]、[S株の解説][sbi-s-recipe] |
| S株の約定タイミング | 注文した時間帯で決まる。**0:00〜7:00 → その日の前場の始値**、7:00〜10:30 → 後場の始値、10:30〜13:30 → **その日の大引け（終値）**、13:30〜24:00 → 翌営業日の前場の始値。取消は受付時間内のみ、訂正はできない | [S株のヘルプ][sbi-s-help]（検索結果の抜粋で確認。ページ本文は文字化けで読めず） |
| S株のコスト | 手数料0円。スプレッドの記載は見つからない（始値・終値そのもので約定すると読める） | [S株の解説][sbi-s-recipe] |
| 単元株 | 取引時間中にリアルタイムで約定。ただし通常100株単位なので、3万円では株価300円以下の銘柄しか買えない | — |
| 差金決済のルール | 同じ日に、同じ銘柄を、同じ資金で「買い→売り→買い」「売り→買い→売り」をすると差金決済（現物取引では禁止）に当たる場合がある。別の銘柄への乗り換えは可能 | [SBI の FAQ][sbi-faq-sakin]、[ヘルプ][sbi-help-sakin] |

- ポイント: **S株は「終値で判定して夜に注文 → 翌朝の始値で約定」がコスト0円でできる**。また「13:30 までに注文 → その日の終値で約定」もできる。この2つを組み合わせると「終値で買って翌朝の始値で売る（夜だけ持つ）」もコスト0円で実行できる（4.4 を参照）
- 未確認: NISA の説明ページに「S株の売却は対象外」という古い記述が残っている（[NISA の取扱商品][sbi-nisa-lineup]）。現在 NISA で S株を売れるかは、口座を開く前に確認が必要

### 2.2 米国株
| 項目 | 内容 | 出典 |
|---|---|---|
| 売買手数料（特定口座） | 約定代金の **0.495%**（税込、上限22ドル）。約定代金2.02ドル以下は0ドル | [米国株の手数料][sbi-us-fee] |
| 売買手数料（NISA） | **0円**（米国個別株・一部の海外 ETF） | [ゼロ革命][sbi-zero]、[米国株の手数料][sbi-us-fee]、[NISA][sbi-nisa] |
| 為替 | リアルタイムの為替取引は手数料0円。ただし買値と売値のレートは同じではない（差の大きさは未確認） | [ゼロ革命][sbi-zero]、[外国株式][sbi-foreign] |
| 単位 | **1株単位**（金額指定で端数を買う方法は、通常の注文では見つからない） | [外国株式][sbi-foreign] |
| 信用取引 | 2026-11-02 から手数料0円（今回は使わない） | [信用取引の手数料0円][sbi-us-margin] |

- 3万円 ≒ 190ドル（1ドル155円）。**1株190ドルを超える銘柄は1株も買えない**。3銘柄に分けるなら1株60ドル程度まで
- 前回の調べ（D-27）では、資金1万円・3銘柄で1株を買えたのは日本株の56%、米国株の6%だった
- ドルのまま持ち続ければ、売買のたびに両替する必要はない（為替のコストは最初と最後だけ）

### 2.3 発注 API・自動売買の規約
- **株式の個人向け発注 API は見つからない**。2026年10月に「SBI 先物・オプション API」と外部ツール（Executo）の接続が始まったが、対象は日経225先物・TOPIX 先物・NY ダウ先物だけ（[プレスリリース 2026-10-19][sbi-api-pr]）
- 「パスワード管理・代理発注等の制限について」というページがある（[注意事項][sbi-proxy]）が、本文は文字化けで読めず未確認。画面の自動操作（スクレイピング）は避けるべき

---

## 3. バックテストでのコストと約定の置き方（案）

運用の流れは「**終値が確定した後に判定 → 次の取引で発注**」とする（ユーザーは日中に発注できる。D-05）。そのため、どの証券会社も **翌営業日の寄付き（始値）付近で約定** と置く。

| 証券会社・市場・口座 | 約定価格 | 片道のコスト | 往復 | 買える単位 |
|---|---|---|---|---|
| PayPay 日本株（課税・NISA 共通） | 翌営業日の始値（予約注文は 9:00:10 ごろの株価） | 0.5% | 1.0% | 金額指定（1,000円以上） |
| PayPay 米国株（課税・NISA 共通） | 翌営業日の始値付近（予約注文は日本時間0:00以降の株価） | 0.7% + 為替35銭/ドル | 約1.85% | 金額指定（1,000円以上） |
| SBI 日本株 S株（課税・NISA 共通） | 翌営業日の始値（または当日の終値） | 0% | 0% | 1株単位 |
| SBI 米国株 特定口座 | 翌営業日の始値 | 0.495% | 約0.99% | 1株単位 |
| SBI 米国株 NISA | 翌営業日の始値 | 0% | 0% | 1株単位 |

- 滑り（狙った価格と実際の約定価格のずれ）: SBI の S株は始値・終値そのもので約定するので0。米国株は寄付きの成行でも少しずれるので片道0.05%を足す。**どの戦略も「片道 +0.1%」の厳しめの条件でも試す**
- 為替: 米国株の成績はドル建てで評価し、ベンチマークの SPY もドル建てにそろえる（円高・円安の影響は別に書く）。PayPay の為替手数料は売買ごとのコストとして入れる
- 配当: 保有中に受け取る配当は損益に入れる

---

## 4. NISA と税金

| 口座 | 利益にかかる税金 | 損失の扱い | 注意点 |
|---|---|---|---|
| NISA（成長投資枠） | **0%** | 他の利益と相殺できず、翌年への繰り越しもできない | 年240万円まで（生涯1,800万円、うち成長投資枠1,200万円）。売っても枠が戻るのは翌年（買ったときの金額ぶん）。レバレッジ型・インバース型 ETF、整理・監理銘柄などは対象外。米国株の配当には米国で10%の税金がかかる |
| 特定口座（源泉徴収あり） | 利益に **20.315%** | 同じ年の中で他の利益と相殺できる。確定申告をすれば3年間繰り越せる | — |

- **資金3万円なら、年240万円の枠で約80回分の買付ができる**（240万 ÷ 3万）。週1回くらいの売買なら枠は足りる。毎日売買する戦略だと秋までに枠を使い切り、その後は特定口座になる
- バックテストでは、**買付額の合計が年240万円に達するまで NISA（非課税）、超えた分は特定口座（20.315%、同じ年の損益は相殺）** として税引後の成績を出す
- 2026年度の税制改正の要望で、金融庁が「売った年のうちに枠を戻す」ことを求めたと報じられている（未確定。[報道][bi-nisa]）
- これまで ROADMAP では「スイングトレードは特定口座」（D-11）としていたが、今回の前提（NISA を使う）に合わせて見直す
- 出典: [三菱UFJ信託銀行の解説][mufg-nisa]、[松井証券の新NISA解説][matsui-nisa]、[SBI証券 NISA][sbi-nisa]

---

## 5. 自動発注 API のある証券会社（参考。次のフェーズ用）

| 証券会社 | API | 対象 | 注意点 |
|---|---|---|---|
| 三菱UFJ eスマート証券 | kabuステーション API（REST） | 日本株など | 利用は無料だが条件あり（ROADMAP の 2026-11-30 の調べ）。Windows のソフトを起動しておく必要がある。[公式][kabu-api] |
| 立花証券 e支店 | e支店 API | 日本株の現物・信用 | 利用料0円、Linux で動く（ROADMAP の 2026-11-30 の調べ）。単元未満株に対応しているかは未確認 |
| moomoo証券 | OpenAPI | 米国株（日本の客は日本株不可） | [moomoo の解説][moomoo-api] |

いずれも「戦略が本当に通用すると分かってから」検討する（D-01、Phase 6）。

---

## 6. これまでの検証で分かっていること（2026-11-28〜30）

前回までのセッションの作業（2026-12-05 にコミット dbaeac3 で main に入れた。`src/auto_stock_trade/backtest.py`、`scripts/experiments/`、`docs/backtests/`、ROADMAP の D-23〜D-33）の要約。今回の検証では、これと重ならないように、また同じ失敗を繰り返さないように使う。

| 検証 | 結果 | 記録 |
|---|---|---|
| 押し目買い（A）・ブレイクアウト（B）、個別株 | PayPay のコストでは10年で -50〜-71%。SBI（コスト0）でも日本株の押し目買いは年率+1.7〜+10.3%で、ETF 保有（+14.3%）に届かない | D-24、D-27 |
| モメンタム・ローテーション（C6） | 今の取扱銘柄で検証すると年率+30〜50%に見えたが、**当時の指数採用銘柄で検証し直すと大きく下がった**（S&P500 で年率+46.1% → +11.0%。差は後知恵によるもの） | D-25、D-30 |
| 指数 ETF のトレンド追随（200日線） | ETF を持ち続けるより悪い | D-25 |
| 全資産・保有期間おまかせ | VT に勝てない | D-31 |
| 個別株のスイング7種・夜間1種・デイトレード3種 | すべて不採用。ただし日本株では **20日高値ブレイク（コスト前 1回+1.50%、t=3.0）** と **夜だけ持つ（コスト前 1回+0.07%、t=3.9）** にコスト前の優位性が見えた | D-32 |
| RSI（短期・中期、逆張り・順張り、78設定×7対象） | プラスにはなるが、**利益は RSI ではなく相場全体の上昇によるもの**。ETF 保有に勝つ設定はなかった。指数 ETF の短期の逆張りにだけ、わずかな力がある | D-33 |

**今回の前提で変わりうる点**
- **最大損失20%（最大ドローダウン20%）が条件になる。** ETF を持ち続けると最大ドローダウンは -31〜-35% で、この条件を満たせない。そのため「ETF の年率に勝つか」ではなく、**同じリスクに抑えた ETF（ETF の一部＋現金）に勝つか** で比べるのが公平（「9. 評価指標と合格ライン（案）」）
- **NISA で利益が非課税になる**（前回は特定口座で20.315%を引いていた）
- **資金3万円**（前回は1万円。1株単位の壁や最低注文金額の問題が少し緩む）

**注意（最終テスト期間の汚れ）**: 前回の検証では 2023年以降を「検証期間」として、RSI・IBS・モメンタム・ブレイクアウトの結果を見ている。**2024年以降を最終テストに使っても、これらの戦略については「一度も見ていない期間」ではない。** 本当にまっさらな確認は、これからのペーパートレード（仮想売買）になる。

---

## 7. 戦略の候補と弱点

「なぜ勝てるかもしれないか」と「どんな相場で負けるか」を並べる。★ はユーザー指定の必須候補。

| # | 戦略 | 中身 | なぜ効くかもしれないか | 弱点・負ける相場 | コストとの相性 | 根拠 |
|---|---|---|---|---|---|---|
| 1★ | **RSI 逆張り** | RSI（2日・14日など）が低いときに買い、回復したら売る。単体版と「終値が200日線より上のときだけ買う」版 | 短期の売られすぎは戻りやすい（投げ売りの行き過ぎ）。200日線の条件で「上昇トレンド中の一時的な下げ」だけを狙う | 1回の利益が小さく、コストに弱い。急落が続く相場（2020年3月、2022年）で連敗する。上昇相場では「持ちっぱなし」に負けやすい。有名なので効果が薄れている可能性 | PayPay ×、SBI 日本株 ○ | [StockCharts の解説][rsi2-stockcharts]、[S&P500 での検証例][rsi2-backtrex]、D-33 |
| 2 | **IBS 逆張り**（指数 ETF） | IBS＝(終値−安値)÷(高値−安値)。安値近くで終わった日に買い、反発で売る | 引けにかけての売りの行き過ぎが翌日戻る | 論文でも「終値から終値」のリターンでは効くが、「始値から始値」にすると効果がほぼ消える。翌朝の始値で買う運用では効きにくい | SBI ○ | [Pandey & Joshi 2023][ibs-arxiv]、D-32 |
| 3 | **月末月初（ターン・オブ・ザ・マンス）** | 月末の数日前に指数 ETF を買い、月初の数日後に売る | 給料・年金・投信の資金が月末月初に入る。米国で90年分のデータで確認され、東証でも研究がある | 年12回しか取引がなく、1回の利益は小さい。知られているので弱まっている可能性。月初に暴落すると負ける | PayPay ×、SBI ○ | [Lakonishok & Smidt 1988][tom-ls]、[Ziemba（東証）][tom-ziemba]、[ニッセイ基礎研究所][nli-tom] |
| 4 | **夜だけ持つ（オーバーナイト）** | 大引けで買い、翌朝の寄付きで売る（SBI の S株ならコスト0円で実行できる） | 株のリターンの多くは夜間（取引時間外）に生まれ、日中はほぼ0かマイナスという研究がある。日本株は前夜の米国株の影響も受ける | 1回の利益がとても小さく（前回の検証でコスト前 +0.07%）、わずかなコストで消える。夜間の急落（米国の暴落）をそのまま受ける。毎日売買するので NISA 枠を早く使い切る。同じ銘柄の毎日の売買は差金決済の扱いに注意 | SBI の S株だけ ○ | [Lou, Polk & Skouras 2019][lps-overnight]、[Stock prices in Japan rise at night][japan-night]、D-32 |
| 5 | **ブレイクアウト**（20日高値・52週高値） | 直近の高値を超えた銘柄を買い、トレンドが続く間は持つ | 投資家は過去の高値を基準にして反応が遅れる（アンカリング）。52週高値に近い銘柄はその後も上がりやすいという研究 | 勝率が低い（3〜4割）。だまし（高値を超えてすぐ下がる）が多い。横ばいの相場で負けが続く。最大ドローダウンが大きくなりやすい | 1回の値幅が大きいので PayPay でも△、SBI ○ | [George & Hwang 2004][gh-52w]、D-32 |
| 6 | **トレンドフォロー**（200日線・10か月線） | 指数 ETF を、移動平均より上なら持ち、下なら現金にする | 大きな下落（2008年など）の大半を避けられ、最大ドローダウンを抑えられる | 横ばいの相場で売り買いを繰り返して損をする。急落からの急回復（2020年）に乗り遅れる。上昇相場では持ちっぱなしに負ける | 取引が少ないのでどちらも○ | [Faber 2007][faber]、D-25 |
| 7 | **モメンタム・ローテーション** | 過去6〜12か月の上昇率が高い銘柄に月1回乗り換える | 上がった銘柄はしばらく上がり続けやすい（世界中で確認されている） | **日本ではモメンタムが弱い** ことが知られている。急な反転（2009年など）で大きく負ける。前回、後知恵を除くと成績が大きく下がった | 取引が少ないのでどちらも○ | [Jegadeesh & Titman 1993][jt-momentum]、[Asness 2011（日本）][asness-japan]、D-30 |
| 8 | **短期リバーサル** | 直近1週間でよく下がった銘柄を買う | 日本株では短期の反転効果が報告されている | 効果は流動性の低い小型株に偏り、取扱銘柄（大型株中心）では弱い。前回の検証でも不合格 | SBI ○ | [日本株の週次リバーサルの研究][jp-reversal]、D-32 |

**検証の順番（案）**: 1（RSI、必須）→ 4（夜だけ持つ）→ 3（月末月初）→ 5（ブレイクアウト＋下落対策）→ 2（IBS）→ 6（トレンドフォローを下落対策として組み合わせる）→ 残り。4・3 は前回まだ「コスト0円の S株」や「最大損失20%」の条件で試していない。

---

## 8. データと検証の注意点

- **生存者バイアス・後知恵**: PayPay の取扱銘柄は「今も残っている人気の銘柄」なので、個別株の検証では成績が良く見える（前回 S&P500 で年率35ポイントの差が出た。D-30）。個別株は **当時の指数採用銘柄**（S&P500・日経225 を Wikipedia の過去の版から復元したもの。main の `index_members`・`research.db`）で検証する
- **データの期間**: 今の DB は 2016-11 からの10年分。学習期間を2015年からにするには、さらに古いデータを取得する必要がある。Yahoo の日本の ETF（1321.T・1306.T）は2016年以前の株価が壊れている（D-32）ので、品質チェックを通ったものだけを使う
- **為替**: 米国株はドル建てで評価する。円建ての成績は為替で大きく変わる（2011年は約80円、2026年は約155〜159円）
- **約定の再現**: 終値で判定して翌営業日の始値で約定する。終値で判定して同じ終値で約定する、という現実にはできない前提は置かない
- **たくさん試すほど偶然が混じる**: 30回のループで30通り試すと、たまたま良く見えるものが出やすい。そのため合格ラインに統計の条件（t値）と、最後に1回だけ使う最終テスト期間を置く

---

## 9. 評価指標と合格ライン（2026-12-05 にユーザーが承認）

### 9.1 評価の前提
- 資金: **3万円**。日本株と米国株はそれぞれ単独で評価する（米国株は3万円をドルに換算し、ドル建てで評価）
- 口座: **NISA**（年240万円の買付を超えた分は特定口座として20.315%を課税）。比較用に「特定口座だけ」の場合も出す
- 証券会社: **PayPay と SBI の両方**で、それぞれのコスト・約定・買える単位（3. の表）を当てる
- 約定: 終値で判定 → 翌営業日の始値
- ベンチマーク: 日本株は **TOPIX 連動 ETF**、米国株は **SPY**。最初に1回だけ買って持ち続ける（コストは買うときだけ、NISA で非課税）。1306.T は2016年より前のデータが壊れていたため、**1348.T（MAXIS トピックス）** を使う（実装時に決定）

### 9.2 期間の分け方
| 区分 | 期間 | 使い方 |
|---|---|---|
| 学習・調整 | 2015-01〜2021-12 | パラメータを選ぶ（200日線などの計算のため、データは2013年後半から取得する） |
| 検証 | 2022-01〜2023-12 | 選んだ設定を試す。ループごとの合否はここで判定する |
| 最終テスト | 2024-01〜直近（2026-11） | **最後に1回だけ**。採用候補（最大3つ）をまとめて1回で判定する |
| ウォークフォワード | 2015〜2023 | 「3年分で設定を選ぶ → 次の1年で試す」を1年ずつずらす（試す年は2018〜2023の6回）。設定の選び方は「その3年で最大ドローダウン20%以内、かつ取引が年5回以上の設定のうち、シャープレシオが最大のもの」（回数の条件は L01 の後に追加。experiments/log.md） |

### 9.3 指標と合格ライン
| 指標 | 何を見るか | 合格ライン |
|---|---|---|
| 1回あたりの期待値（コスト・税引後） | 1回の売買で平均何%増えたか | 検証期間でプラス。ウォークフォワードの試験期間全体で **t値2.0以上**（偶然ではないことの目安） |
| 年率リターン（コスト・税引後） | 資金3万円が1年に何%増えたか（円でいくらかも書く） | **プラス**、かつ **「リスクをそろえた ETF」以上**（9.4） |
| 最大ドローダウン | 資産のピークからの最大の下落（日々の時価） | **20%以内**（学習・検証・最終テストのすべての期間で） |
| シャープレシオ | リターン ÷ 値動きの大きさ（年率） | **0.5以上** |
| プロフィットファクター | 総利益 ÷ 総損失 | **1.2以上** |
| 取引回数 | 判定に足りる回数があるか | 検証期間で **20回以上**。年5回未満の戦略は偶然と区別できないので、単独では合格にしない |
| ウォークフォワード | 試験の6年のうちプラスの年数、効率（試験期間の年率 ÷ 学習期間の年率） | **4年以上プラス**、効率 **0.5以上** |
| 頑健性 | コストを片道 +0.1% にした場合、パラメータを1段ずらした場合 | どちらでも期待値がプラスのまま |
| 実行できるか | 最低注文金額・1株単位・NISA 枠・発注できる時間 | 守れない売買はバックテストでも行わない |

- t値の基準: 前回（D-32）は多くの戦術を一度に試したので3.0にした。今回はループごとに1つずつ試し、最後に最終テストもあるので2.0とする

### 9.4 ベンチマークとの比べ方
ETF をそのまま持ち続けると、最大ドローダウンは -31〜-35%（前回の検証）で、20% の条件を満たせない。そのため比較は2本立てにする。
1. **そのままの ETF**: 年率・最大ドローダウン・シャープレシオを並べて見せる（参考）
2. **リスクをそろえた ETF**（合否に使う）: 「ETF を一部だけ持ち、残りは現金」の組み合わせ。ETF の割合は、戦略が株を持っていた平均の割合にそろえる。戦略の年率がこれを下回るなら、「ETF を少し持ってあとは現金で置いておく」ほうが手間もかからず良い、ということになる

### 9.5 合否とループの止め方
- **合格** = 9.3 の条件をすべて検証期間で満たすこと。そのうえで最終テスト期間でも満たせば「採用候補」
- 判定は証券会社ごと（PayPay と SBI）に行う。どちらかで合格すれば、その証券会社での採用候補とする
- 同じ戦略のパラメータ調整は5回まで。合格しなければ別の戦略に移る。ループは30回まで、直近10回で改善がなければ止める
- 前回までに2023年以降の結果を見た戦略（RSI・IBS・モメンタム・ブレイクアウト）は、最終テストの結果を割り引いて読む。**本当の確認はこの後のペーパートレード**

---

## 10. 出典一覧

### PayPay証券
- [pp-top]: https://www.paypay-sec.co.jp/
- [pp-cost]: https://www.paypay-sec.co.jp/service/cost/ （取引コスト）
- [pp-jp-rule]: https://www.paypay-sec.co.jp/stock/rule/ （日本株の取引ルール）
- [pp-jp-reserve]: https://www.paypay-sec.co.jp/stock/rule/reserve/ （日本株の予約注文）
- [pp-us-rule]: https://www.paypay-sec.co.jp/us-stock/rule/ （米国株の取引ルール）
- [pp-24h]: https://media.paypay-sec.co.jp/cat4/jisha261130 （24時間取引、Nasdaq の23時間取引）
- [pp-100yen]: https://media.paypay-sec.co.jp/cat4/jisha260728 （米国株の最低金額）
- [pp-terms]: https://www.paypay-sec.co.jp/privacy/user/ （取引ツール利用規約）
- [pp-regulation]: https://www.paypay-sec.co.jp/privacy/regulation/ （約款・規程集。本文は未読）
- [soico]: https://www.soico.jp/no1/news/securities/4368 （第三者の比較記事。指値の有無）

### SBI証券
- [sbi-zero]: https://www.sbisec.co.jp/visitor/zero-revolution （ゼロ革命）
- [sbi-s-help]: https://search.sbisec.co.jp/v2/popwin/help/trade_stock_07_01.html （S株の約定タイミング）
- [sbi-s-recipe]: https://go.sbisec.co.jp/media/report/investment_recipe/investment_recipe_260409.html （S株の解説、2026-04-09）
- [sbi-nisa-lineup]: https://www.sbisec.co.jp/visitor/nisa/lineup （NISA の取扱商品）
- [sbi-nisa]: https://www.sbisec.co.jp/visitor/nisa
- [sbi-foreign]: https://www.sbisec.co.jp/visitor/foreign （外国株式）
- [sbi-us-fee]: https://www.sbisec.co.jp/ETGate/WPLETmgR001Control?OutSide=on&getFlg=on&burl=search_foreign&cat1=foreign&cat2=none&dir=info&file=foreign_info230808_us_commission.html （米国株の手数料）
- [sbi-us-margin]: https://go.sbisec.co.jp/media/report/fo_america_margin_intro/fo_america_margin_intro_10.html （米国株の信用取引手数料0円）
- [sbi-api-pr]: https://search.sbisec.co.jp/v2/popwin/info/home/irpress/home_prestory261019_011530.pdf （先物・オプション API、2026-10-19）
- [sbi-proxy]: https://search.sbisec.co.jp/v2/popwin/attention/trading/stock_12.html （パスワード管理・代理発注等の制限。本文は未読）
- [sbi-faq-sakin]: https://faq.sbisec.co.jp/answer/5ed9fa8e878c430011c177d1/ （差金決済）
- [sbi-help-sakin]: https://search.sbisec.co.jp/v2/popwin/help/trade_stock_10_01.html

### NISA・税金
- [mufg-nisa]: https://www.tr.mufg.jp/life-shisan/comic/yorosiku_vol_8.html （投資枠の再利用）
- [matsui-nisa]: https://www.matsui.co.jp/nisa/nisa2024/ （新NISA の概要）
- [bi-nisa]: https://www.businessinsider.jp/article/2609-nisa-day-trading-still-impossible/ （枠の当年中の復活の要望に関する報道）

### API
- [kabu-api]: https://kabu.com/item/kabustation_api/default.html
- [moomoo-api]: https://www.moomoo.com/jp/learn/python-openapi-guide-for-us-stocks

### 戦略の根拠
- [rsi2-stockcharts]: https://chartschool.stockcharts.com/table-of-contents/trading-strategies-and-models/trading-strategies/rsi-2
- [rsi2-backtrex]: https://backtrex.com/en/backtests/connors-rsi-2-sp-500 （ツール会社の検証例。2016〜2026年の S&P500 で年率+1.7%、持ちっぱなしは+13.5%）
- [ibs-arxiv]: https://arxiv.org/abs/2306.12434 （Pandey & Joshi, Using Internal Bar Strength as a Key Indicator for Trading Country ETFs）
- [tom-ls]: https://doi.org/10.1093/rfs/1.4.403 （Lakonishok & Smidt, Are Seasonal Anomalies Real? A Ninety-Year Perspective）
- [tom-ziemba]: https://ideas.repec.org/h/wsi/wschap/9789814405461_0011.html （Ziemba, 東証の季節性）
- [nli-tom]: https://www.nli-research.co.jp/files/topics/40541_ext_18_0.pdf?site=nli （TOPIX の日中・夜間と月替わり効果）
- [lps-overnight]: https://personal.lse.ac.uk/polk/research/TugOfWar.pdf （Lou, Polk & Skouras, A Tug of War: Overnight Versus Intraday Expected Returns）
- [japan-night]: https://ideas.repec.org/a/eee/japwor/v15y2003i4p391-406.html （Stock prices in Japan rise at night）
- [gh-52w]: https://doi.org/10.1111/j.1540-6261.2004.00695.x （George & Hwang, The 52-Week High and Momentum Investing）
- [faber]: https://papers.ssrn.com/sol3/papers.cfm?abstract_id=962461 （Faber, A Quantitative Approach to Tactical Asset Allocation）
- [jt-momentum]: https://doi.org/10.1111/j.1540-6261.1993.tb04702.x （Jegadeesh & Titman 1993）
- [asness-japan]: https://www.aqr.com/Insights/Research/Journal-Article/Momentum-in-Japan-The-Exception-that-Proves-the-Rule
- [jp-reversal]: https://www.kurims.kyoto-u.ac.jp/~kyodo/kokyuroku/contents/pdf/1682-03.pdf （日本株の週次リバーサルと流動性）

[pp-top]: https://www.paypay-sec.co.jp/
[pp-cost]: https://www.paypay-sec.co.jp/service/cost/
[pp-jp-rule]: https://www.paypay-sec.co.jp/stock/rule/
[pp-jp-reserve]: https://www.paypay-sec.co.jp/stock/rule/reserve/
[pp-us-rule]: https://www.paypay-sec.co.jp/us-stock/rule/
[pp-24h]: https://media.paypay-sec.co.jp/cat4/jisha261130
[pp-100yen]: https://media.paypay-sec.co.jp/cat4/jisha260728
[pp-terms]: https://www.paypay-sec.co.jp/privacy/user/
[pp-regulation]: https://www.paypay-sec.co.jp/privacy/regulation/
[soico]: https://www.soico.jp/no1/news/securities/4368
[sbi-zero]: https://www.sbisec.co.jp/visitor/zero-revolution
[sbi-s-help]: https://search.sbisec.co.jp/v2/popwin/help/trade_stock_07_01.html
[sbi-s-recipe]: https://go.sbisec.co.jp/media/report/investment_recipe/investment_recipe_260409.html
[sbi-nisa-lineup]: https://www.sbisec.co.jp/visitor/nisa/lineup
[sbi-nisa]: https://www.sbisec.co.jp/visitor/nisa
[sbi-foreign]: https://www.sbisec.co.jp/visitor/foreign
[sbi-us-fee]: https://www.sbisec.co.jp/ETGate/WPLETmgR001Control?OutSide=on&getFlg=on&burl=search_foreign&cat1=foreign&cat2=none&dir=info&file=foreign_info230808_us_commission.html
[sbi-us-margin]: https://go.sbisec.co.jp/media/report/fo_america_margin_intro/fo_america_margin_intro_10.html
[sbi-api-pr]: https://search.sbisec.co.jp/v2/popwin/info/home/irpress/home_prestory261019_011530.pdf
[sbi-proxy]: https://search.sbisec.co.jp/v2/popwin/attention/trading/stock_12.html
[sbi-faq-sakin]: https://faq.sbisec.co.jp/answer/5ed9fa8e878c430011c177d1/
[sbi-help-sakin]: https://search.sbisec.co.jp/v2/popwin/help/trade_stock_10_01.html
[mufg-nisa]: https://www.tr.mufg.jp/life-shisan/comic/yorosiku_vol_8.html
[matsui-nisa]: https://www.matsui.co.jp/nisa/nisa2024/
[bi-nisa]: https://www.businessinsider.jp/article/2609-nisa-day-trading-still-impossible/
[kabu-api]: https://kabu.com/item/kabustation_api/default.html
[moomoo-api]: https://www.moomoo.com/jp/learn/python-openapi-guide-for-us-stocks
[rsi2-stockcharts]: https://chartschool.stockcharts.com/table-of-contents/trading-strategies-and-models/trading-strategies/rsi-2
[rsi2-backtrex]: https://backtrex.com/en/backtests/connors-rsi-2-sp-500
[ibs-arxiv]: https://arxiv.org/abs/2306.12434
[tom-ls]: https://doi.org/10.1093/rfs/1.4.403
[tom-ziemba]: https://ideas.repec.org/h/wsi/wschap/9789814405461_0011.html
[nli-tom]: https://www.nli-research.co.jp/files/topics/40541_ext_18_0.pdf?site=nli
[lps-overnight]: https://personal.lse.ac.uk/polk/research/TugOfWar.pdf
[japan-night]: https://ideas.repec.org/a/eee/japwor/v15y2003i4p391-406.html
[gh-52w]: https://doi.org/10.1111/j.1540-6261.2004.00695.x
[faber]: https://papers.ssrn.com/sol3/papers.cfm?abstract_id=962461
[jt-momentum]: https://doi.org/10.1111/j.1540-6261.1993.tb04702.x
[asness-japan]: https://www.aqr.com/Insights/Research/Journal-Article/Momentum-in-Japan-The-Exception-that-Proves-the-Rule
[jp-reversal]: https://www.kurims.kyoto-u.ac.jp/~kyodo/kokyuroku/contents/pdf/1682-03.pdf
