# Nego API 仕様(契約)v1 — 2026-11-14(2026-11-15:AI 同士の価格交渉・写真・お知らせを追加。2026-12-07:WebSocket を追加)

ベース URL:ローカル `http://localhost:8000`。JSON。日時は ISO 8601。金額は **円(整数)**。
認証:`Authorization: Bearer <token>`。
- 本番(AUTH_MODE=firebase):token = Firebase ID トークン
- 開発(AUTH_MODE=dev):token = `dev:<任意のuid>`(例 `dev:alice`)。テストとローカル用
エラー:`{"detail": {"code": "<機械向けコード>", "message": "<日本語>"}}`。401 未ログイン / 403 権限なし / 404 なし / 409 状態の衝突 / 413 大きすぎ / 415 対応していない種類 / 422 入力不正・出品禁止 / 429 回数の上限。
入力の形そのものが違うとき(必須の項目が無い・型が違う・範囲の外)は FastAPI の標準の 422(`detail` が配列)。上の形になるのは、この文書に code を書いてあるエラー。

## 型
- User: `{id, name, created_at}`
- ItemSummary: `{id, title, price, category, condition, image_url, status, cluster_id, like_count, created_at, auto_negotiation, image_ai_generated}`(status = `on_sale` | `sold`)
  - `auto_negotiation: bool` … 売り手が最低価格を設定していて販売中なら true(だれにでも見える。金額は出ない)
  - `image_ai_generated: bool` … 画像が、見本データ用に AI が作ったイメージなら true(画面で「AI 生成のイメージ」と明記するため)
- ItemDetail: ItemSummary + `{description, brand, predicted_price, cluster_label, cluster_label_ja, seller: {id, name}, liked, min_price}`(liked は未ログインなら false。cluster_label_ja は 2026-11-15 追加)
  - `min_price: int | null` … **出品者本人が認証つきで読んだときだけ値が入る。それ以外(ほかの人・未ログイン・正しくないトークン)は必ず null**
- Order: `{id, item_id, item_title, price, created_at}`
- Offer: `{id, item_id, item_title, buyer: {id, name}, amount, message, ai_comment, status, created_at}`(status = `pending` | `accepted` | `rejected`)
- Negotiation / Image / Notification: 下の各節
- PriceEstimate: `{predicted_price, low, high, currency: "JPY", basis: [{feature, value, effect}], model: {name, mae, r2, trained_rows}, available}`(モデルが無いとき available=false で数値は null)

## エンドポイント
| メソッド | パス | 認証 | 入力 | 出力 |
|---|---|---|---|---|
| GET | /health | — | | `{status:"ok"}` |
| POST | /auth/register | ✔ | `{name}` | User(既にあれば名前を更新して返す) |
| GET | /me | ✔ | | User(未登録は 404 code=not_registered) |
| GET | /categories | — | | `{categories:[str], conditions:[str]}` |
| GET | /clusters | — | | `{clusters:[{id,label,label_ja,count}]}`(ホームのチップ用。中身が寄せ集めのクラスタは出さない。下の「クラスタの名前」) |
| GET | /items | 任意 | query: q, category, cluster, status(既定 on_sale), limit(既定 24, 最大 100), offset | `{items:[ItemSummary], total}` |
| GET | /items/{id} | 任意 | | ItemDetail |
| POST | /items | ✔ | `{title, description, category, brand?, condition, price, image_url?, min_price?}` | 201 ItemDetail。禁止物なら 422 code=prohibited。min_price が 1 未満か price より大きいと 422 code=invalid_min_price |
| PATCH | /items/{id}/min-price | ✔(出品者のみ) | `{min_price: int \| null}`(必須。null = 自動交渉をやめる) | ItemDetail。他人は 403 code=not_seller、範囲の外は 422 code=invalid_min_price |
| POST | /items/{id}/auto-negotiate | ✔ | `{max_price, persona?, pace?}`(1〜9,999,999。persona は下の「買い手 AI のキャラ」、pace は下の「進め方」) | Negotiation(下の「AI 同士の価格交渉」) |
| POST | /items/{id}/ai-clerk | — | `{mode: "qa" \| "pitch", question}` | `{reply, highlights, disclaimer, source}`(下の「AI 専属店員」) |
| GET | /items/{id}/negotiations | ✔ | | `{negotiations:[Negotiation]}` 新しい順 |
| POST | /items/{id}/purchase | ✔ | | 201 Order。自分の商品 403 code=own_item、売り切れ 409 code=sold |
| GET | /items/{id}/price-estimate | — | | PriceEstimate |
| GET | /items/{id}/similar | — | query: limit(既定 8) | `{cluster_id, cluster_label, cluster_label_ja, items:[ItemSummary]}` |
| POST | /items/{id}/like | ✔ | | `{like_count, liked:true}` |
| DELETE | /items/{id}/like | ✔ | | `{like_count, liked:false}` |
| POST | /items/{id}/offers | ✔ | `{amount, message?}` | 201 Offer(自分の商品は 403、sold は 409) |
| GET | /items/{id}/offers | ✔(出品者のみ) | | `{offers:[Offer]}` |
| POST | /offers/{id}/accept | ✔(出品者のみ) | | Offer(accepted。同じ商品のほかの pending は rejected。pending でなければ 409 `already_decided`) |
| POST | /offers/{id}/reject | ✔(出品者のみ) | | Offer(pending でなければ 409 `already_decided`) |
| GET | /me/items | ✔ | | `{items:[ItemSummary]}` |
| GET | /me/orders | ✔ | | `{orders:[Order]}` |
| GET | /me/offers | ✔ | | `{offers:[Offer]}`(自分が出した提案) |
| POST | /ai/describe | ✔ | `{title, category, condition, brand?, keywords?}` | `{description, source}`(source = `gemini` | `fallback`) |
| POST | /ai/price | ✔ | `{title, category, brand?, condition}` | PriceEstimate(日本語の商品名は Gemini で英訳してから予測。英訳は 8 秒であきらめ、元の名前のまま予測する。`GET /items/{id}/price-estimate`・`POST /items` も同じ) |
| POST | /ai/check | ✔ | `{title, description, category}` | `{ok, reason, source}`(Gemini は 8 秒であきらめ、キーワードの規則だけで `source: fallback`。`POST /items` の審査も同じ) |
| POST | /ai/negotiate | ✔ | `{item_id, amount}` | `{acceptance: "high"|"mid"|"low", reply, seller_tip, predicted_price, source}` |
| POST | /images | ✔ | multipart/form-data、フィールド名 `file` | 201 `{id, url, content_type}`(下の「写真」) |
| GET | /images/{id} | — | | 画像のバイト列。無ければ 404 code=image_not_found |
| POST | /ai/describe-image | ✔ | `{image_id}` | `{title, category, condition, brand, description, source}`(下の「写真」) |
| POST | /ai/negotiation-preview | — | `{list_price, min_price, max_price, pace?}`(3 つは 1〜9,999,999 の整数。pace は下の「進め方」。返り値にも `pace`) | 規則の試し台の結果(下の「規則の試し台」)。min_price > list_price は 422 code=invalid_min_price |
| POST | /ai/attention | — | `{title, category, condition, brand?, price}` | いつも `{available: false}`(下の「いいねされやすさ」) |
| GET | /ai/info | — | | `{gemini: {connected, model}, ml: {…, attention: {available: false, reason}}, negotiation: {rule, simulation, paces}}`(`negotiation` は下の「AI 同士の交渉の成績表」。`paces` は進め方の一覧 `[{key, label, description}]`。`simulation.conditions[]` に進め方ごとの数字 `paces: [{key, label, efficiency, rounds_mean, seller_share_mean, buyer_saving_mean, guess_rate}]`) |
| GET | /me/notifications | ✔ | query: limit(既定 20、1〜100) | `{unread_count, notifications:[Notification]}` 新しい順 |
| POST | /me/notifications/read-all | ✔ | | `{unread_count: 0}` |
| POST | /auctions | ✔ | `{item_id?, title, description?, image_url?, start_price, reserve_price, duration_seconds?, mode?, seed_demo_bots?}` | 201 部屋(下の「AI ライブ競り」) |
| GET | /auctions/active | — | | `{auctions:[…]}` 開催中と直近の部屋、最大 10 件 |
| GET | /auctions/{join_code} | 任意 | | 部屋の状態・参加者・結果(締切を過ぎていればここで締める) |
| POST | /auctions/{join_code}/bids | guest は —、member は ✔ | `{nickname, cap, persona?, strategy?, note?, guest_token?}` | `{bid_id, guest_token, nickname, persona, strategy, cap, updated}` |
| GET | /auctions/{join_code}/me | `X-Auction-Token` か ✔ | | 自分の入札の結果 |
| POST | /auctions/{join_code}/close-now | ✔(作った本人のみ) | | `GET /auctions/{join_code}` と同じ形 |
| WebSocket | /ws | ✔(最初のメッセージ) | `{type:"auth", token}` | お知らせができた合図(下の「WebSocket」) |

## クラスタの名前(2026-11-15 追加。既存の項目は変えていない)
- `label` / `cluster_label`:学習時に自動で付いた英語のラベル(例 `Men: nike / air / max`)。今までどおり。
- `label_ja` / `cluster_label_ja`:画面に出す短い日本語名(12字以内。例 `ナイキ スニーカー`)。手作業で付けた対応表 `models_ml/cluster_labels_ja.json` から引く。**画面にはこちらを出す。**
  - 日本語名が無いクラスタは英語のラベルと同じ値が入る。クラスタが付いていない商品(`cluster_id` が null)は `cluster_label_ja` も null。
- 出る場所:`GET /clusters` の各要素の `label_ja`/`GET /items/{id}`・`POST /items` の `cluster_label_ja`/`GET /items/{id}/similar` の `cluster_label_ja`/`GET /ai/info` の `ml.cluster.clusters[]` の `label_ja` と `hidden`。
- 隠すクラスタ:中身が寄せ集めのクラスタ(対応表で `hidden: true`。今は 23・28・31 の3つ。理由は対応表に書いてある)は `GET /clusters` に出さない。
  隠すのは一覧だけ。その商品の詳細の `cluster_id`/`cluster_label_ja`、`GET /items/{id}/similar`、`GET /items?cluster=<id>` は今までどおり動く。

## AI 同士の価格交渉(2026-11-15 追加)

売り手は「ここまでなら下げてよい」最低価格(`min_price`)を、買い手は「ここまでなら出せる」上限(`max_price`)を、それぞれ自分の AI にだけ伝える。
2つの AI が最大4往復して、合意額を出す。

**合意するか・いくらかは数字の規則で決める(`app/services/negotiation_rule.py`。説明できるように Gemini には任せない)。Gemini は各往復のせりふだけを書く。**

規則(r = 1..4):
- **合意するかどうかは `max_price >= floor`(floor = item.min_price)だけで決まる。** 歩み寄り方には左右されない
- `max_price >= price` のときは1往復目で定価で合意(`rounds` は 1 つ。buyer_offer = seller_ask = price。定価より高くは買わせない)
- **どちらの AI も、限度に達していない限り、毎往復かならず歩み寄る**(2026-12-07 の夜に変えた。必ず守る性質。テストは `tests/test_negotiation_rule.py` の
  `test_side_not_at_its_limit_moves_every_round` と `_check_invariants`):2 往復目からは、買い手の提示は前の往復より高く、売り手の提示は前の往復より安い。
  同じ金額をくり返すのは、限度に達していて動けないときだけ
- 出せる金額は 100 円きざみの「はしご」。どの段を出すかは、交渉ごとに乱数で決める(歩み寄る幅が一定だと、提示を 1 つ見るだけで相手の限度額を逆算できてしまうため)
- 乱数の種は、交渉のたびにサーバーが作る予測できない値(128 ビット。`negotiation_rule.new_seed()`)。保存もしないし、返り値にも入れない。
  2026-12-07 までは「商品 id・買い手 id・その買い手の何回目か」から作っていた。どれも買い手が知っている値なので、
  買い手が手元で同じ乱数を作り、返ってきた提示額と合う最低価格を探せば、最低価格を言い当てられた(レビューで見つかり、直した。
  テストは `test_buyer_cannot_replay_the_negotiation_to_find_the_floor`)
- 買い手のはしご(安い順):出発点 `start` → 100 円単位 → max_price。**買い手の AI が提示として出すのは、max_price の 1 つ手前の段まで**
  (買い手の限度 = max_price より安い、いちばん高い 100 円単位。max_price が 100 円以下なら `start`)。max_price そのものは出さない(2026-12-08 に変えた。
  それまでは、不成立のときと、max_price が 300 円以下のときに出していて、出品者が記録で買い手の上限を見られた)
  - `start` = min(price の 70%, max_price × a)を 100 円単位に切り捨て(a は 0.70〜0.90 の乱数。`BUYER_START_SHARE`)。
    ただし、max_price より安い 100 円単位のうち上から 3 つ目より高くはしない(上限に着く前に 3 回上げられるように)。max_price が 300 円以下なら、いちばん下の段から。
    不成立になる交渉(max_price < floor)では、上から 4 つ目より高くはしない(4 往復目も上限の手前の段を出すので、1 段多く要る)
  - 1〜3 往復目の `buyer_offer`:はしごの下から 60% まで(`BUYER_REACH`。少なくとも 3 段)を 3 つの帯に分け、帯ごとに 1 段ずつ選ぶ。max_price の段は入らない
  - 4 往復目の `buyer_offer`:合意するときは合意額(下の「4 往復目」)。不成立のときは、3 往復目より高く、買い手の限度以下の 100 円単位から、乱数で 1 つ
    (いつも限度にはしない。規則は公開しているので、いつも限度なら、出品者は「最後の提示 + 100 円以内が上限」と分かる)。3 往復目がもう限度なら、同じ金額のまま
  - 2026-12-07 までは `start` = min(max_price, price の 70%)だったので、max_price が price の 70% 以下の買い手は 1 往復目から max_price を出し、動けなかった
- 売り手のはしご(高い順):price → 100 円単位 → 売り手の AI が自分から見せる下限 `limit`。売り手の限度 = `limit`
  - `limit` = price − (price − floor) × s(s は 0.60〜0.90 の乱数)を 100 円単位に切り上げ。
    **s が 1 にならないので、売り手の提示は最低価格まで下がらない**(floor = price のときだけ、提示は price のまま)
  - 1〜3 往復目の `seller_ask`:price から `limit` の 1 つ手前までを 3 つの帯に分け、帯ごとに 1 段ずつ選ぶ。4 往復目(不成立のとき)は `limit`
- はしごが 3 段に足りないとき(買い手:max_price が 300 円以下。不成立になる交渉では 400 円以下。売り手:price と floor の差が小さい。目安は 300〜400 円より小さい)は、
  1 段ずつ進んで、限度に着いたあとは同じ金額をくり返す。その往復のせりふは、同じ金額をもう一度お願いする形になる(下の「せりふ」)
- 1〜3 往復目:買い手の提示が「売り手がその往復に出すはずの金額」以上になったら、**売り手は買い手の提示額で受けて合意する**(2026-12-07 の夜に変えた)。
  - 合意額 = 買い手の提示。ただし、売り手が前の往復に出した `seller_ask` より高くはしない(買い手は、そこまで上げれば売ってもらえるので、それ以上は出さない)
  - **記録(`rounds`)の合意した往復は `buyer_offer` = `seller_ask` = 合意額。** 売り手が出すはずだった金額は、記録にもせりふにも出さない。`rounds` は合意した往復で終わる
  - それまでは「2つの中間」で合意し、売り手が出すはずだった金額を `seller_ask` に残していた。「¥9,400 出す」と言う買い手に売り手が ¥9,100 で売ることになり、
    売り手がどこまで下げる気だったか(¥8,800)が買い手に分かった
- 4 往復目(最後。2026-12-07 に変えた):`max_price >= floor` なら必ず合意する。合意額は **floor と「上の端」のあいだの、乱数で決めた位置**。
  - 上の端 `ceiling` = min(max_price, seller_ask[3])(買い手の上限と、売り手が 3 往復目に見せた提示の低いほう。売り手が一度見せた金額より高くは売らない)
  - 位置 t は 0.15〜0.85 の一様な乱数(`negotiation_rule.SETTLE_SHARE`)。位置で決めた金額 = ceiling −「(ceiling − floor) × (1 − t) を 100 円単位に四捨五入した下げ幅」。
    下げ幅は (ceiling − floor) を 100 円単位に切り捨てた額まで。だから必ず floor 以上・ceiling 以下で、ceiling から 100 円きざみの金額になる
  - 買い手の AI も最後の往復で歩み寄る:合意額は `buyer_offer[3]` + 100 円以上にする(ceiling までしか上げない)。位置で決めた金額がそれより安ければ、
    合意額は min(ceiling, `buyer_offer[3]` + 100)。そうでなければ、位置で決めた金額が合意額
  - **記録(`rounds`)の 4 往復目は `buyer_offer` = `seller_ask` = 合意額**(買い手の AI が合意額を提示し、売り手の AI が同じ金額で受ける)。
    買い手の上限 `max_price` は、合意額がちょうど max_price になったときの合意額として出るだけ(2026-12-07 の途中までは、4 往復目の `buyer_offer` が max_price そのものだった)
  - `max_price < floor` なら不成立
- **一度出した金額を取り消さない**(必ず守る性質。テストは `tests/test_negotiation_rule.py` の `_check_invariants`):合意額は、それまでに買い手が出したどの提示よりも安くなく、
  それまでに売り手が見せたどの提示よりも高くない
- 不成立の `rounds` は 4 つ。`buyer_offer` はどれも max_price より安く(max_price が 1 円のときだけは 1 円)、`seller_ask` はどれも最低価格より高い
  (必ず守る性質。テストは `test_buyer_max_is_not_in_the_record_when_no_deal` と `_check_invariants`)
- 金額は 100 円単位とは限らない(price そのものが出る往復がある。4 往復目の合意額は ceiling から 100 円きざみなので、max_price に端数があれば端数が付く)

せりふ(`app/services/ai.py`。Gemini への指示と、Gemini が使えないときの定型文の両方。2026-12-07 の夜に変え、2026-12-09 に限度を言う言い方の検査と書き方をそろえる処理を足した):
- 金額を動かした往復:歩み寄る言い方(定型文の例「もう少し歩み寄って、¥4,800ではいかがでしょうか。」)
- 前の往復と同じ金額を出した往復(限度に達して動けない):「歩み寄って」とは言わない
  - 売り手:同じ金額をもう一度お願いする(「¥1,400でお願いできればと思います。」)。**「これ以上のお値下げは難しいです」のような、限界だという言い方はしない。**
    売り手の AI がくり返す金額は「自分から見せる下限」で、本当の最低価格ではない。4 往復目の合意額は規則が決めるので、その下限より安い金額で受けることがあり
    (シミュレーションで合意の 4〜12%。せりふは「わかりました。最後ですので、¥◯◯でお譲りします。」)、限界だと言わせると嘘になる
  - 買い手:「¥200でお願いできればと思います。これ以上は難しいです。」(買い手がくり返す金額は、上限の手前の限度。上限が 300 円以下、不成立になる交渉では 400 円以下のときだけ起こる)。
    くり返したあとで、最後の往復に規則がそれより高い金額で合意させるとき(上限が 300 円以下の買い手の合意)は、「これ以上は難しいです」と言わず、
    売り手と同じく「¥200でお願いできればと思います。」とだけ言う(言ったあとで上がると嘘になる)
- 合意した往復:買い手が出した金額を、売り手がそのまま受ける(「ありがとうございます。¥9,400でお譲りします。」。4 往復目に売り手が下げて受けるときは「わかりました。¥4,400でお譲りします。」)。
  「¥◯◯のつもりでしたが」のように、売り手が出していない金額は言わない
- 不成立の最後の往復の売り手:**いつも決まった文**「残念ですが、¥4,500でも折り合いませんでしたので、今回は見送ります。」(`_decline_line`)。
  `source` が `gemini` のときも、このせりふだけは Gemini に書かせない(Gemini の返事のこの欄は見ない。Gemini には、前後がつながるよう、この文を伝える)。
  2026-12-09 の本番で、Gemini がここで「6500円まで下げられますが、残念ですが今回は見送ります。」と言った。¥6,500 は売り手の AI が見せた下限で、
  本当の最低価格ではない(同じ商品が ¥6,200 で合意した)ので、嘘だった。交渉を終える文は限界を言いやすく、言う中身は金額と見送ることだけで決まっているので、定型文にした
- 書き方:金額は `¥6,500` の形(画面と同じ)、文の終わりは「。」。Gemini にそう指示したうえで、返事もそろえ直す(`_tidy`:「6500円」「6,500円」「￥6500」→「¥6,500」、
  「？」「！」→「。」。言っている内容は変えない)。本番では「6500円」と書かれ、文の終わりが「？」の交渉と「。」の交渉があった
- Gemini の返事は、次のどれかに当たったら使わない(全体を定型文にする。`_valid_messages`):
  - 前の往復と同じ金額を出した側のせりふに「歩み寄」が入っている
  - 売り手のせりふに、自分がどこまで下げられるかを言う・ほのめかす言い方が入っている(どの往復でも。`SELLER_LIMIT_WORDS`:
    難しい・厳しい・これ以上・限界・限度・精一杯・ギリギリ・最大限・できる限り・ここまで・までなら・までしか・までが・までで・下限・最低・底値・下げられ・値下げでき・値引きでき・安くでき ほか)
  - 買い手のせりふに、自分がいくらまで出せるかを言う・ほのめかす言い方が入っている(どの往復でも。`BUYER_LIMIT_WORDS`:
    上限・予算・最高で・限界・限度・精一杯・ギリギリ・最大限・できる限り・ここまで・までなら・までしか・までが・までで)
  - どちらかのせりふで、金額のすぐ後ろに「まで」「より下」「より上」「以下」「以上」「未満」が付いている(どの往復でも。`_AMOUNT_UP_TO`。2026-12-12 追加)。本物の Gemini がキャラ付きで
    「¥21,600まで出すから」「¥23,700まで上げてみますね」「¥27,600まで下げてご提案いたします」と書き、上の一覧をすり抜けた。動詞(出す・払う・上げる・下げる…)の
    言いかえは数えきれないので、金額のすぐ後ろで見る。「上げて¥4,000で」「¥28,600に下げて」「前回より安く¥4,500で」は通す
    (`test_buyer_amount_with_up_to_is_not_used`・`test_seller_amount_with_down_to_is_not_used`・`test_up_to_check_blocks_only_the_real_lines_that_hint_a_limit`)
  - 買い手のせりふに「これ以上は難しい」の仲間(`BUYER_HOLD_WORDS`:難しい・厳しい・これ以上・出せ・上げられ・払え)が入っている。
    ただし、限度に着いて同じ金額をくり返し、そのあとも金額が上がらない往復だけは通す(定型文もそこでだけ言う)
  - 2026-12-09 までは「歩み寄」と「難しい」しか見ていなかったので、上の本番のせりふがすり抜けた。言い方の一覧は、本番で Gemini が書いた 16 本のうち
    その 1 本だけを弾き、残りの 15 本は通る範囲にしてある(`test_the_lines_gemini_wrote_in_production_pass_except_the_one_that_claimed_a_limit`)。
    「¥6,600ならお譲りできます」「値下げして¥6,600で」のような、金額を出すだけの言い方は通す(「¥6,600までお値下げします」は 2026-12-12 から弾く。上の `_AMOUNT_UP_TO`)
  - 定型文は、この検査をそのまま通る(乱数の 3,000 組。`test_no_line_states_or_hints_at_its_own_limit`)
  必ず守る性質としてテストしている(`tests/test_auto_negotiation.py` の `test_no_line_says_coming_closer_when_the_amount_did_not_move`・
  `test_seller_never_claims_a_limit_and_never_reveals_what_it_would_have_asked`・`test_no_line_states_or_hints_at_its_own_limit`・
  `test_gemini_lines_where_the_seller_claims_a_limit_are_not_used`・`test_gemini_lines_where_the_buyer_hints_at_the_ceiling_are_not_used`)
- 2026-12-07 の夜までは、往復の番号だけでせりふを決めていたので、同じ金額をくり返しながら「もう少し歩み寄って」と言っていた
  (乱数の組で、買い手が同じ額をくり返す交渉が 7 割、一度も動かない交渉が 5 割あった)

4 往復目を変えた理由:2026-12-07 までは、4 往復目に提示が届けば「2つの中間」、届かなければ「max_price そのもの」で合意していた。
規則を 1 万回ずつ回して測ると、分け合える幅(max_price − floor)の 79〜89% を売り手が取り、合意の 34〜60% が買い手の上限ちょうどだった
(売り手は最低価格まで下げて見せず、買い手は最後に上限を出すため)。いまの規則では 45〜55%(細かくは 44.8〜54.5%)・13〜18%。
数字と決め方は [negotiation_report.md](negotiation_report.md)。

### `POST /items/{id}/auto-negotiate`(認証必須・買い手)
入力 `{"max_price": int, "persona": "standard", "pace": "balanced"}`(max_price は 1 以上 9,999,999 以下。範囲の外は標準の 422。persona・pace は任意。下の「買い手 AI のキャラ」「進め方」)

返り値 200(Negotiation):
```json
{
  "id": "交渉記録の UUID",
  "item_id": "…",
  "outcome": "agreed",
  "agreed_price": 5800,
  "list_price": 6500,
  "max_price": 6000,
  "rounds": [
    {"round": 1, "buyer_offer": 4900, "buyer_message": "…", "seller_ask": 6300, "seller_message": "…"}
  ],
  "offer_id": "…",
  "source": "gemini",
  "rule": "合意の決め方(日本語の文)",
  "ai_inputs": {
    "given": ["商品名", "各往復の提示額", "前の往復から金額を動かしたか(動かせない場合も)", "結果(合意額か、不成立か)"],
    "withheld": ["売り手の最低価格", "買い手の上限"]
  },
  "created_at": "…",
  "buyer": {"id": "…", "name": "…"},
  "persona": "standard"
}
```
- `persona`(2026-12-12 追加): この交渉で使った買い手 AI のキャラ。POST の返り値だけに入れた値が入る。DB には保存しないので、`GET /items/{id}/negotiations` ではいつも `standard`
- `pace`(2026-12-12 追加): この交渉の進め方。`persona` と同じく POST の返り値だけ。DB には保存しないので、一覧ではいつも `balanced`(出品者に買い手の進め方は見せない)
- `outcome`: `agreed` | `no_deal`。`agreed_price` と `offer_id` は no_deal なら null
- `max_price`: 買い手本人への返り値にだけ入る(出品者が読むと null)
- **取引ごとの「得」は、本人の側だけ**(2026-12-08)。得 = 取引しなかった場合と比べた得(買い手は `max_price − agreed_price`、出品者は `agreed_price − 自分の min_price`)。
  API は新しい項目を足していない。買い手の画面は、自分への返り値の `max_price` と `agreed_price` から引き算する。出品者の画面は、自分にだけ返る
  商品の `min_price`(`GET /items/{id}`)と `agreed_price` から引き算する。比べるのは、いま設定している最低価格(交渉した時点の最低価格は、記録に持っていない)。
  交渉のあとで最低価格を変えると差額も変わるので、画面は「いまの最低価格 ¥s と比べて ¥X 高い金額で合意しました」と、何と比べているかを書く
  (合意額がいまの最低価格より安いときは出さない。交渉した時点の最低価格との差は、下の合意のお知らせの文に入っている)。
  売り手の最低価格・2 人の得の合計(上限 − 最低価格)・分け方の割合は、どの返り値にも入れない(合計を買い手に見せると、自分の上限を知っている買い手が最低価格を引き算で出せる。
  テストは `tests/test_auto_negotiation.py` の `test_agreed_then_purchase_at_agreed_price` が返り値の項目を全部数えている)
- `source`: せりふの出どころ。`gemini` | `fallback`(Gemini が使えない・10 秒たっても返らない・返事の形が違う・せりふの金額が違う・限度を言う言い方が入っているときの定型文)。
  Gemini を待つのは、最初の 1 本を出したときから数えて 10 秒まで(`app/services/ai.py` の `NEGOTIATION_GIVE_UP_SECONDS`。3 秒で出す 2 本目もこの中)。
  過ぎたら定型のせりふで返す。金額・結果・お知らせは規則で決まっているので同じ。ほかの AI の機能の待ち時間は変えていない
  `gemini` のときも、金額の書き方と文の終わりはそろえ直してあり、不成立の最後の売り手のせりふだけは決まった文(上の「せりふ」)
- `ai_inputs`(2026-12-09 追加): せりふを書く Gemini に渡す項目(`given`)と、渡さない項目(`withheld`)の**名前**。画面の「Gemini に渡すもの・渡さないもの」が、そのまま出す。
  - 入っているのは項目の名前だけで、金額は 1 つも入らない。買い手が読んでも出品者が読んでも同じ内容(`GET /items/{id}/negotiations` でも同じ)
  - `given` は、プロンプトの材料を作る所(`app/services/ai.py` の `_negotiation_material()`)が使っている名前そのもの。画面に決め打ちで書くと、
    プロンプトを変えたときに画面が嘘になるので、サーバーから返す(テストは `tests/test_auto_negotiation.py` の `test_ai_inputs_list_is_what_the_prompt_is_made_of`)
  - プロンプトに出てくる金額は、やりとりに出ている提示額(買い手と出品者の両方に見える金額)だけ。最低価格・上限は、せりふを書く関数が引数で受け取らない
    (`test_limits_reach_neither_the_prompt_nor_the_ai_inputs_list`)。合意額がたまたま限度額と同じ金額になることはあるが、その金額が限度額だとは Gemini に伝えない
  - **`withheld` が意味するのは「限度額としては渡していない」まで。** Gemini が限度額を推測できない、という意味ではない。Gemini は各往復の提示額と、
    買い手の AI が限度に着いて動けない往復の「動けない」という印を受け取る(`given` の 3 つ目)ので、そこから推測できる可能性がある。
    画面も「提示額や交渉の進み方から推測されることはあります」と書く(「知らない」「聞き出されても答えられない」とは書かない)
  - いまのプロンプトの作りを返す(記録ごとに保存した値ではない)。`source` が `fallback` の記録(Gemini が使えなかった・返事を使わなかった)でも同じ一覧が付く
- `buyer`: 契約の案では一覧(GET)だけにあったが、POST の返り値にも入れている(同じ形にするため)
- 合意したら、同じトランザクションで、既存の offers に `status=accepted, amount=agreed_price` の行を作る(`offer_id`)→ 既存の購入(`POST /items/{id}/purchase`)が合意額で通る。出品者には `auto_negotiation_agreed` のお知らせが届く
  (文の最後に、出品者本人の得が付く:「…¥4,300 で合意しました(あなたが入れた最低価格 ¥4,000 より ¥300 高い金額です)」。最低価格は、交渉した時点の値。
  このお知らせは出品者にしか届かない。合意額が最低価格ちょうどなら「…ちょうどの金額です」)
- エラー(上から順に確かめる): 商品なし 404 `item_not_found` / 自分の商品 403 `own_item` / 売り切れ 409 `sold_out` / 売り手が最低価格を設定していない 409 `auto_negotiation_disabled` /
  この買い手がこの商品ですでに承諾済みの交渉を持っている(出品者が手で承諾したものも含む)409 `already_agreed` / 回数の上限 429 `too_many_negotiations`
- 不成立のあと、同じ買い手は上限を変えてやり直せる。1 商品につき 1 人 5 回まで(成立・不成立を合わせて数える。6 回目が 429)
- せりふを待っている間に商品が売れたときは、合意を作らずに 409 `sold_out`
- 売り切れのコードは、この API だけ `sold_out`(購入・手動の交渉は今までどおり `sold`)

### `GET /items/{id}/negotiations`(認証必須)
- 出品者本人: この商品の全記録(`max_price` は null)
- それ以外: 自分が買い手の記録だけ(`max_price` つき)。記録が無ければ空の配列
- 返り値 `{"negotiations": [Negotiation]}` 新しい順

### 相手の限度額について(正直な注意)
- 限度額そのものは表示しない:`min_price` は出品者本人にしか返さない。`max_price` は買い手本人にしか返さない。売り手の提示(`seller_ask`)は最低価格まで下がらず、
  歩み寄る幅は毎回違うので、提示から最低価格を式で 1 つに決めることはできない。乱数の種はサーバーだけが作り、どこにも返さない。Gemini にも「最低価格」「上限」としては渡さない。
- **それでも、提示額と合意額から最低価格の見当は付く。** 「まったく分からない」ではない。規則のシミュレーションで数えた数字
  (最低価格も上限も 100 円きざみ、買い手は規則を知っているが乱数の種は知らない、という置き方。条件は 3 つ。詳しくは [negotiation_report.md](negotiation_report.md)):
  - **不成立 1 回**(わざと低い上限を入れてもよい):売り手は「出品価格と最低価格の差」の 60〜90% まで下げて見せるので、最後の提示から範囲を計算できる。
    有力な候補は 3〜4 通りまで絞られ、いちばん有力な 1 つを言えば 34〜43% で当たる(交渉する前は 36〜59 通り・約 3%)。
  - **不成立を 5 回**(1 商品につき 1 人 5 回まで)くり返して重ねると、有力な候補は 2 通り、当たる割合は 64〜74%。ここは直していない。
  - **合意 1 回**:4 往復目の合意額は最低価格と上限のあいだに来るので、合意額そのものが手がかりになる。有力な候補は 3〜5 通り(中央値)、当たる割合は 32〜48%
    (4 往復目を変える前は 27〜38%。やりとりを直す前の規則は 27〜46%)。合意した買い手は、その商品ではもう交渉し直せない(`already_agreed`)。
  - (直す前の参考)乱数の種を買い手が作れた 2026-12-07 までは、不成立 1 回で 89〜92% 当たった。
- **買い手の上限が、出品者に分かるとき**(出品者は、自分の商品の交渉の記録を全部見られる):
  - **上限そのものは、合意しても不成立でも、記録の提示に出ない。** 買い手の AI は上限より下から始め、上限の手前までしか上げない。4 往復目で合意するときの提示は合意額になる
    (シミュレーションで、上限が読み取れる合意は 0%。2026-12-07 の途中までは 74〜97%。不成立の記録に上限が出る割合は 0%。2026-12-08 までは 100%)。
    出るのは、合意額がちょうど上限になったとき(合意額として。出品者には、それが上限だとは分からない)と、上限が 1 円の買い手(出せる金額が 1 円しか無い)だけ。
  - **不成立のとき、出品者には「上限は、買い手の最後の提示(4 往復目の `buyer_offer`)より高い」ことは分かる。** 「最後の提示のすぐ上の 100 円以内が上限」と
    当て推量すると、シミュレーションで 36〜49% 当たる(上げられる段が少ないと、選べる段が 1 つしか無い)。
  - 買い手の AI が同じ金額をくり返したら、上限はその金額より高く、100 円以内(上限が 300 円以下、不成立になる交渉では 400 円以下の買い手だけ)。
  - 買い手の 1 往復目の提示は「出品価格の 70%」か「上限の 70〜90%」の低いほうなので、出品者は 1 往復目の提示から、上限のおおよその範囲までは見当が付く。
- ほかに分かること:
  - 買い手は、上限を変えてやり直すことで、最低価格の範囲を狭められる(成立したら「最低価格は合意額以下」、不成立なら「上限より高い」と分かる)。だから 1 商品につき 1 人 5 回までにしている。
  - 売り手の AI が同じ金額をくり返したら、それは売り手の AI が自分から見せる下限。本当の最低価格はそれより低い
    (差は、出品価格と最低価格の差の 1〜4 割)。

### AI 同士の交渉の成績表(`GET /ai/info` の `negotiation`。2026-12-07 追加、2026-12-07 の夜に形を変えた)
規則のシミュレーションの結果(**人の交渉のデータではない**。最低価格と上限の置き方は仮定)。数字は `models_ml/negotiation_sim.json` を読んで返すだけで、
API の中では計算しない。測り直しは `python -m scripts.simulate_negotiation`。
返すのは **いまの規則の数字だけ**(買い手・売り手から見て、どんな得があるか)。2026-12-07 の夜までは「直す前(`before`)/直した後(`after`)」を並べて返していたが、
利用者には要らないのでやめた(開発の記録は [negotiation_report.md](negotiation_report.md) に残してある)。
2026-12-08 に、円で見た得(`yen_by_price`)を足した。画面の成績表は「限度が重なれば必ず合意 → 取引しなかった場合と比べて 2 人とも損をしない(幅を分け合う。数直線と円の例)→ 金額は公開した規則が決める → 限界」の順に出す。
```json
{
  "rule": "合意の決め方(日本語の文。交渉の返り値の rule と同じ)",
  "simulation": {
    "available": true,
    "what": "何の数字かの説明",
    "runs_per_condition": 10000,
    "secrecy_runs_per_condition": 2000,
    "conditions": [
      {
        "key": "sample", "label": "ふつうの出品", "assumption": "仮定の説明(利用者向けの日本語の文)",
        "runs": 10000, "feasible": 5464, "agreed": 5464, "unsafe": 0,
        "buyer_saving_mean": 0.036, "discount_mean": 0.126, "seller_gain_mean": 0.029,
        "seller_share_mean": 0.448, "at_max_rate": 0.143, "at_floor_rate": 0.134, "one_sided_rate": 0.073,
        "lowball": [
          {"cut": 0.0, "no_deal_rate": 0.0, "gain_mean": 0.036, "gain_when_agreed_mean": 0.036},
          {"cut": 0.05, "no_deal_rate": 0.426, "gain_mean": 0.045, "gain_when_agreed_mean": 0.078},
          {"cut": 0.1, "no_deal_rate": 0.755, "gain_mean": 0.029, "gain_when_agreed_mean": 0.118}
        ],
        "yen_by_price": [
          {"list_price": 1500, "agreed": 879, "buyer_gain_yen_mean": 26, "seller_gain_yen_mean": 36},
          {"list_price": 4000, "agreed": 965, "buyer_gain_yen_mean": 133, "seller_gain_yen_mean": 104}
        ],
        "still_rate": 0.057, "guess_rate": 0.439, "buyer_max_known_rate": 0.0,
        "probing": {"after_1_no_deal": 0.413, "after_5_no_deals": 0.74}
      }
    ]
  }
}
```
- 割合は 0〜1。`feasible` = 合意できる組(上限 ≥ 最低価格)、`agreed` = 合意した数
- `unsafe`:最低価格割れ・上限超え・出品価格超え・合意できない組での合意の件数(0 のはず)
- 買い手の得 `buyer_saving_mean`:合意額が上限より平均で何割安いか((上限 − 合意額)÷ 上限)。`discount_mean`:出品価格より平均で何割安いか
- 売り手の得 `seller_gain_mean`:合意額が最低価格より平均で何割高いか((合意額 − 最低価格)÷ 最低価格)
- 分け方 `seller_share_mean`:分け合える幅(上限 − 最低価格)のうち売り手が取った割合の平均(買い手の分は 1 − これ)。
  `at_max_rate` / `at_floor_rate`:買い手の上限ちょうど / 最低価格ちょうどの合意(どちらかが幅を全部取った合意)の割合
  `one_sided_rate`:分け合える幅が 200 円以上ある組だけで数えた、どちらかが幅を全部取った合意の割合(幅が 100 円しかない組は、100 円きざみなので必ずどちらかが取る)
- `lowball`:買い手が本当の上限より `cut` だけ低い金額を上限として入れたとき(0 = 正直に入れる)。`no_deal_rate` = 合意できたはずなのに不成立になる割合、
  `gain_when_agreed_mean` = 成立したときの得((本当の上限 − 合意額)÷ 本当の上限)、`gain_mean` = 不成立を 0 として入れた平均
- `yen_by_price`:円で見た得。出品価格ごと(¥1,500・¥3,000・¥4,000・¥6,500・¥12,000・¥30,000 の 6 行。上の例は 2 行だけ)に、合意した組(`agreed`)の平均。
  `buyer_gain_yen_mean` = 上限 − 合意額、`seller_gain_yen_mean` = 合意額 − 最低価格(どちらも、取引しなかった場合と比べた得。足すと、分け合える幅の平均)。
  出品価格をまぜて平均しない理由:¥30,000 の商品に引っぱられる(「ふつうの出品」で全部をまぜると買い手の得は平均 ¥374、中央値は ¥100)。画面は ¥4,000 の行を例に出す
- `still_rate`:2 往復目からの提示のうち、前の往復と同じ金額だった割合(限度に達した AI が動けない往復)
- `guess_rate`:合意のあと、買い手がいちばん有力な最低価格を 1 つ言ったら当たる割合。`buyer_max_known_rate`:合意したとき、出品者が記録と規則から買い手の上限を確実に読み取れる割合
- `probing`:わざと不成立にして探る買い手が最低価格を言い当てる割合(不成立 1 回・5 回)
- `conditions` は 3 つ(`sample`・`default_max`・`wide`)。ファイルが無い・いまの規則と違う規則で測った数字のときは `simulation` が `{"available": false}` だけになる
  - 「いまの規則と同じか」は、JSON の `rule`(往復の数・買い手の出発点と進む範囲・丸める単位・売り手の下げ幅・最後の位置の範囲と、規則の指紋)を、
    いまの `negotiation_rule.constants()` と `fingerprint()` に突き合わせて決める。指紋は、決まった 60 組の交渉の結果から作るので、数字を変えても計算の中身を変えても変わる

## 規則の試し台(2026-12-07 追加。ログインなし)

だれでも、自分で入れた 3 つの数字で、AI 同士の価格交渉の規則を何度でも試せる。**本番と同じ `negotiation_rule.negotiate()` を呼ぶ**(`tests/test_negotiation_preview.py` の `test_calls_the_production_rule_with_a_fresh_server_seed`)。

### `POST /ai/negotiation-preview`(認証なし)
入力 `{"list_price": int, "min_price": int, "max_price": int}`(出品価格・売り手の最低価格・買い手の上限)
- どれも 1 以上 9,999,999 以下の **整数**(`"5000"` や `5000.0` も受け付けない)。形・範囲の外は標準の 422
- `min_price > list_price` は 422 `invalid_min_price`(`max_price` は出品価格より高くてもよい。そのときは 1 往復目に出品価格で合意)

返り値 200:
```json
{
  "outcome": "agreed",
  "agreed_price": 4400,
  "list_price": 5000,
  "rounds": [
    {"round": 1, "buyer_offer": 3300, "buyer_message": "…", "seller_ask": 4900, "seller_message": "…"}
  ],
  "source": "fallback",
  "rule": "合意の決め方(日本語の文)",
  "ai_inputs": {"given": ["商品名", "…"], "withheld": ["売り手の最低価格", "買い手の上限"]}
}
```
- `outcome`・`agreed_price`・`rounds` の意味は Negotiation と同じ(上の「AI 同士の価格交渉」の規則そのもの)
- **DB に書かない・読まない**(本物の商品の最低価格は使わない)。**Gemini を呼ばない**(せりふは定型文なので `source` はいつも `fallback`)
- `ai_inputs` は Negotiation と同じ内容(本番の交渉で Gemini に渡す項目・渡さない項目の名前)。試し台そのものは Gemini を呼ばないので、
  画面は「実際の交渉では」と範囲を付けて出す
- 乱数の種はリクエストごとにサーバーで作る(`secrets`)。同じ 3 つの数字でも、歩み寄り方は毎回変わる(合意するかどうかは変わらない)
- 入れた `min_price`・`max_price` は返り値に入れない
  (画面は、自分で入れた 2 つの数字を持っているので、不成立のとき「上限が最低価格に ¥◯◯ 届きませんでした」と出している。本番の交渉の画面では出さない)
- 記録しないので `id`・`offer_id`・`created_at`・`buyer` は無い

## 写真(2026-11-15 追加)

### `POST /images`(認証必須、multipart/form-data、フィールド名 `file`)
- JPEG / PNG / WebP、2MB(2,097,152 バイト)まで。それ以外 415 `unsupported_image`、大きすぎ 413 `image_too_large`
- 種類は**ファイルの中身(先頭のバイト列)**で決める。リクエストの Content-Type とファイル名は見ない。返り値の `content_type` は中身から決めた値
- 返り値 201 `{"id": "UUID", "url": "https://<バックエンド>/images/<id>", "content_type": "image/jpeg"}`
- `url` の先頭は環境変数 `PUBLIC_BASE_URL`。未設定なら、リクエストが届いた URL
- 出品時は、この `url` を今までどおり `image_url` に入れる

### `GET /images/{id}`(認証なし)
- 画像のバイト列。`Cache-Control: public, max-age=31536000, immutable`。無ければ 404 `image_not_found`

### `POST /ai/describe-image`(認証必須)
入力 `{"image_id": "UUID"}`(無い id は 404 `image_not_found`)

返り値 200:
```json
{"title": "…", "category": "Men", "condition": "Good", "brand": "Nike", "description": "…", "source": "gemini"}
```
- `category` と `condition` は `GET /categories` の値のどれか、または null(自信がないとき・選択肢に無い値が返ってきたとき)。`title`・`brand`・`description` も null あり
- Gemini が使えないときは 200 で `{"title": null, "category": null, "condition": null, "brand": null, "description": null, "source": "fallback"}`

### `image_ai_generated`
- 出品のとき、`image_url` の末尾が `/images/<id>` で、その写真の種類が `ai_generated` なら true。それ以外(写真なし・利用者の写真・外部の URL)は false
- `POST /images` で入る写真の種類はいつも `upload`。`ai_generated` の写真は、見本データを入れるスクリプトだけが作る

## お知らせ(アプリ内。2026-11-15 追加)

### `GET /me/notifications?limit=20`(認証必須)
```json
{"unread_count": 2, "notifications": [
  {"id": "…", "type": "offer_received", "message": "「…」に ¥5,800 の価格交渉が届きました", "item_id": "…", "read": false, "created_at": "…"}
]}
```
- type: `offer_received`(出品者へ)/ `offer_accepted` `offer_rejected`(買い手へ)/ `item_sold`(出品者へ)/ `auto_negotiation_agreed`(出品者へ。AI が代わりに合意したこと)
- `offer_rejected` は、出品者がほかの交渉を承諾して自動で断られた買い手にも届く
- 新しい順。`unread_count` は limit に関係なく未読の全体の数。message の商品名は 30 字で切る
- お知らせができたことは、WebSocket(下の「WebSocket」)ですぐ知らせる。つないでいない画面は、30 秒ごとにここを読む

### `POST /me/notifications/read-all`(認証必須)→ `{"unread_count": 0}`

## WebSocket(お知らせの合図。2026-12-07 追加)

お知らせ(上の節)が作られたとき、宛先の利用者がつないでいれば、「新しいお知らせがある」という合図をすぐ送る。
REST の API は何も変えていない。WebSocket が使えなくても、画面は今までどおり `GET /me/notifications` を 30 秒ごとに読んで動く。

### URL
- `ws://localhost:8000/ws`(本番は `wss://<API のホスト>/ws`)。URL にトークンやクエリは付けない(付けても見ない)。

### 認証(つないでから最初のメッセージで送る)
1. 画面がつなぐ。サーバーは、ページの出どころ(`Origin` ヘッダー)を CORS と同じ設定(`CORS_ORIGINS`・`CORS_ORIGIN_REGEX`)で確かめる。
   許可していない出どころは、つなぐ段階で断る(HTTP 403)。`Origin` が無い接続(ブラウザ以外)は通す
   - 続けて、接続の枠を 1 つ取る。**サーバー全体で同時に開ける WebSocket は 50 本まで。まだ認証していない接続も 1 本と数える。**
     上限に達していたら、受け入れずに、つなぐ段階で断る(HTTP 403)
2. 画面が 5 秒以内に `{"type": "auth", "token": "<token>"}` を送る。token は REST の `Authorization: Bearer <token>` と同じもの
   (本番 = Firebase の ID トークン、開発 = `dev:<uid>`)。検証の中身も REST と同じ(`app/auth.py`)
3. 通れば、サーバーが `{"type": "ready"}` を返す。これ以後、合図が届く
4. 通らなければ(トークンが無い・正しくない・5 秒以内に届かない・利用者登録がまだ・最初のメッセージが auth でない)、
   サーバーは番号 **4401** で切る。何も届かない

トークンを URL に入れない理由:URL はサーバーやプロキシのログに残る。ブラウザの WebSocket は `Authorization` ヘッダーを付けられないので、最初のメッセージで受け取る。

### サーバーから届くメッセージ
| メッセージ | いつ |
|---|---|
| `{"type": "ready"}` | 認証が通ったとき(1 回) |
| `{"type": "notification", "notification_type": "offer_received", "item_id": "…"}` | 自分あてのお知らせが作られ、**DB に commit できた後** |
| `{"type": "pong"}` | 画面が `{"type": "ping"}` を送ったとき |

- `notification_type` は Notification の `type` と同じ(`offer_received` / `offer_accepted` / `offer_rejected` / `item_sold` / `auto_negotiation_agreed`)。`item_id` はその商品
- **文や金額は入れない。** 合図を受けた画面が `GET /me/notifications`(と、開いている商品のデータ)を読み直す。正しい内容は、いつも REST の応答
- 同じ人が複数の画面(タブ・端末)でつないでいれば、全部に届く。他人あての合図は届かない
- commit の前には送らない。rollback した出来事(売り切れで失敗した購入など)は送らない
- AI 同士の価格交渉が不成立のときは、お知らせを作らないので、合図も無い

### 画面から送れるメッセージ
- `{"type": "auth", "token": "…"}`(最初の 1 回)
- `{"type": "ping"}`(つながっているかの確認。サーバーは `pong` を返す)
- それ以外は無視する。1 メッセージは 8,192 字まで

### 切れたときの扱い
| 切れ方 | 番号 | 画面がすること |
|---|---|---|
| 認証が通らない | 4401 | 待ち時間をのばしながらつなぎ直す(トークンを取り直して送る) |
| サーバー全体の同時接続が上限(50 本)に達している | つなぐ段階で断られる(HTTP 403。ブラウザには 1006 と見える) | 待ち時間をのばしながらつなぎ直す(30 秒おきまで) |
| 本番(Cloud Run)が 1 本の接続を最長 5 分(リクエストの制限時間 300 秒)で切る・通信が切れた・サーバーの再起動 | 1006 など | 1 秒後につなぎ直す。失敗が続いたら 2 → 5 → 10 → 30 秒と待ち時間をのばす |

- つなぎ直すたびに、認証をやり直す(だから、切れた Firebase のトークンで居続けることは、本番では最長 5 分)
- **切れているあいだの合図は、あとから届かない(ためておかない)。** 画面は、`ready` を受け取ったら 1 回 `GET /me/notifications` を読み、
  つながっていないあいだは 30 秒ごとに読む。お知らせそのものは DB にあるので、取りこぼさない
- つなぎ直して `ready` を受け取った画面は、開いている商品ページのデータ(商品・届いた交渉・AI が交渉した記録)も読み直す。
  切れているあいだに売れた商品が、古い表示のまま残らないようにするため(サーバーが送るのは `ready` だけ。読み直すのは画面の仕事)
- 同時接続の上限を 50 本にしている理由:Cloud Run は WebSocket 1 本を「処理中のリクエスト 1 つ」と数える(本番は 1 台・同時 80 まで)。
  WebSocket だけで枠を使い切らないよう、残りを REST のために空けている。上限を超えた画面は、30 秒ごとの読み込みで動く
- 枠は、接続を受け入れる前に取る(認証の前の接続も数える)。認証メッセージを送らない接続をいくつ開かれても、
  同時に開いている WebSocket は 50 本を超えず、REST の分は残る。認証しない接続は 5 秒で切れて、枠が空く
  (`test_unauthenticated_connections_count_toward_the_limit`)。枠を埋められているあいだ、新しくつなぐ画面は断られて、30 秒ごとの読み込みで動く
- つながっている人の一覧は、サーバーのプロセスのメモリの中にある。**インスタンスが 2 台以上になると、別の台につながっている人には合図が届かない**
  (いまの本番は最大 1 台。届かなかった場合も、30 秒ごとの読み込みで追いつく)

## いいねされやすさ(2本目の教師あり学習。載せていない)
- モデルを検証した結果、精度が事前の基準に届かなかったので載せていない(test AUC 0.612 < 0.65。[ml/LIKE_REPORT.md](../ml/LIKE_REPORT.md))。
- `POST /ai/attention`(認証不要。入力 `{title, category, condition, brand?, price}`)は、いつも `{"available": false}` だけを返す。画面はこれを見て欄を出さない。
- `GET /ai/info` の `ml.attention` は `{"available": false, "reason": "…載せていない理由…"}`。

## AI ライブ競り(2026-12-12 追加。共通契約 spec_major_contract.md の 2 章)

会場の全員がスマホで上限とキャラを 1 回入れるだけ → 締切後、大画面で AI 代理人が競り合い、上限の低い順に降りていく → 最後の 1 人が落札。
コードは `app/routers/auctions.py` → `app/services/auctions.py`(締め処理)/ `auction_rule.py`(金額)/ `auction_ai.py`(せりふ)→ `app/repositories/auctions.py` → `app/models/auction.py`。
テーブルは `auctions`・`auction_bids`(マイグレーション 0003。既存のテーブルには触らない)。`auction_bids.strategy`(戦略)はマイグレーション 0004 で足した(既存の行は `normal`)。

### 決め方(ヴィックリー型 = 2 番目に高い上限で決まる)
- 下限 = max(開始価格, 最低落札価格)。下限以上の上限が 0 件なら不成立(`no_sale`)。
- 勝者 = 上限がいちばん高い人(同額なら先に入れた人。上書きしても入れた順番は変わらない)。
- 落札額 = 2 人以上なら `min(勝者の上限, 100円単位に切り上げ(max(下限, 2番目に高い上限)))`、1 人なら `min(勝者の上限, 切り上げ(下限))`。
- 上限は **100 円単位だけ**受け付ける(それ以外は 422)。こうすると切り上げても「上限を偽っても得をしない」が崩れない。
  `tests/test_auction_rule.py::test_honesty_is_best_exhaustive` が ¥1,000〜¥5,000(500 円刻み)× 3 人 × 嘘の全通り × 開始・最低落札価格 4 組 = 78,732 組を総当たりし、嘘で得をする組が 0 件であることを確かめている。
- キャラ(`persona`)は金額の計算に渡さない(せりふの口調だけ)。
- 戦略(`strategy`:`aggressive` 攻め/`normal` ふつう/`cautious` 控えめ。2026-12-12 追加)も金額の計算に渡さない(せりふの演出だけ)。キャラとは別の項目で、組み合わせて使う。
  `tests/test_auction_rule.py::test_strategy_does_not_change_money` と `tests/test_auctions_api.py::test_strategy_does_not_change_money_through_the_api` で、どの戦略でも勝つ人と落札額が同じことを確かめている。

### 秘密
- **勝者の上限はどこにも返さない**。負けた人の上限は、時計が降りた価格(`events[].price`・`second_highest_cap`)として見える(競りの性質上、隠せない)。
  同額で決着したときだけは、落札額 = 勝者の上限になる(規則の性質)。
- **最低落札価格(`reserve_price`)はどの出力にも入れない**(作った本人にも返さない)。
  ただし値そのものは、規則の性質で分かることがある:入札が 1 人のときと、2 番目の上限が最低落札価格に届かなかったときは、
  落札額 = 最低落札価格(100 円単位に切り上げ)になる。不成立のときは、いちばん高かった人の上限も「降りた価格」として出る。どちらも漏れではなく規則の形。
- 上限(`cap`)を返すのは、入れた本人への `POST …/bids` と `GET …/me` だけ。
- ゲストの合言葉(`guest_token`)は SHA-256 の値だけを DB に保存する。20 文字未満の合言葉が送られてきたら使わずに新しく発行する。

### `POST /auctions`(認証必須)→ 201
入力 `{item_id?, title(1..80), description?(0..400), image_url?, start_price, reserve_price, duration_seconds(30..300, 既定 90), mode("guest"|"member", 既定 guest), seed_demo_bots(既定 false)}`
- `reserve_price < start_price` は 422 `invalid_reserve`。商品名・説明に禁止語があれば 422 `prohibited`
- **`mode: "member"`(本番購入モード)は、環境変数 `AUCTION_MEMBER_MODE=true` のときだけ**。既定(false)では 422 `member_mode_unavailable`「本番購入モードの競りは準備中です」。
  Demo Day は体験モード(guest)だけにする:落札額が出品価格を超える・先に AI 交渉で合意した金額と二重になる・途中で売れたときの扱いが、まだ決まっていないため
- `item_id` を付けるときは、自分が出品した売れていない商品だけ(他人の商品は 403 `not_seller`、売り切れは 409 `sold`)。`ai_market_price` はその商品の価格予測(無ければ null)
- `seed_demo_bots: true` で仕込みの AI 代理人 3 人(`アキラ(執事)`/`みさき(大阪)`/`たかし(マニア)`)が入る。上限は最低落札価格の 0.85〜1.35 倍に乱数でばらす(100 円単位)
  体験モード(guest)だけ。`mode: "member"`(お金が動く)と一緒に送ると 422 `demo_bots_guest_only`(本物の買い手の落札額を押し上げるさくら入札になるため)。参加者の `is_demo_bot` が true になるのは仕込みの 3 人だけ
- `sales_pitch` は Gemini(5 秒であきらめて定型文。部屋を作るときに 1 回。10 秒待っても実測で間に合わなかったので、ボタンを長く止めないことを優先)。
  商品名・説明に無い誇張・断定(「激レア」「新品同様」「保証付き」など)と、知らない金額が入っていたら定型文
- 返り値:`{id, join_code(6桁), title, image_url, start_price, ai_market_price, sales_pitch, mode, status, entry_closes_at, server_now, created_by_me}`

### `GET /auctions/active`(認証なし)
`{"auctions": [{join_code, title, image_url, start_price, mode, status, participant_count, entry_closes_at, server_now}]}`。
開催中(締切の近い順)を先に、次に締めた部屋の新しい順で最大 10 件。
締切を過ぎたのにだれも GET せず `open` のまま残った部屋は、開催中に数えない(一覧の先頭を占めないように)。その部屋は、だれかが GET したときに締まる。

### `GET /auctions/{join_code}`(認証なし。付ければ `created_by_me` が決まる)
共通契約 2-3 の形。`participants[]` は `{bid_id, nickname, persona, note, is_demo_bot, joined_at}`(上限は無い)。`status != "closed"` のとき `result` は null。
- **締め処理は遅延評価**:締切を過ぎて `open` のままなら、この GET(か `/me`・`/close-now`)が締める。
  `UPDATE auctions SET status='closing' WHERE id=… AND status='open'` が通った 1 リクエストだけが計算する(同時に何人来ても 1 回)。
  Gemini を待つ間(最大 10 秒。全員のせりふと実況を 1 回の問い合わせで書く)にほかの人が GET すると `status: "closing"`(`result: null`)が返るので、画面は少し待って読み直す。
  `closing` のまま 20 秒たったら(締めていたリクエストが落ちた)、次の GET が定型文で締め直す。
- `result.events[].kind`:`drop`(降りた。上限の低い順)/`final_duel`(残り 2 人になった)/`sold`(落札)/`no_sale`(不成立。最後の 1 件)。
  `at_ms` は演出の時刻(開始価格から落札額まで 14〜18 秒)。`line` はキャラの口調のせりふ(Gemini。だめなら定型文)
- `sales_pitch`・`result.commentary`・`result.events[].line` の金額は `¥5,800` の形、数字は半角にそろえて返す(検査の後で整える。`ai.format_yen`)。AI 専属店員の `reply`・`highlights` も同じ
- `result.commentary` は実況 2 行。`result.source` は `gemini | fallback`(せりふの出どころ。金額は関係ない)。
  定型文の 2 行目は事実どおり:2 番目の上限で決まったときだけ「2番目に高い上限で決まりました」、入札が 1 人・2 番目が最低落札価格に届かないときは「最低落札価格で落札」、不成立は「また挑戦してください!」。
  Gemini のせりふ・実況は、「上限」「最低落札」「サクラ」などの言葉、悪口、知らない金額(「1万円」「5千円」の書き方も含む)があれば全部を定型文にする(商品名の中の数字=型番などは言ってよい)
  落札した人のひとことと実況で、落札した人がもっと出せたと読める言い方(`WINNER_LIMIT_WORDS`:出せ・払え・余裕・予算・全力 など。落札のひとことは「¥◯◯まで」も)があっても定型文にする(2026-12-12。落札した人の上限は見せないため)
- 演出(`events[].at_ms`)は最長 18 秒。同じ上限の人が多くても、順番を保ったまま 18 秒に縮める
- Gemini の返事は、知らない金額(3 桁以上の数字で、画面に出ている価格以外)・長すぎ・禁止語が 1 つでもあれば全部捨てて定型文にする

### `POST /auctions/{join_code}/bids`(guest は認証なし、member は認証必須)
入力 `{nickname(1..20), cap(100円単位), persona?, strategy?, note?(0..60), guest_token?}` → 200 `{bid_id, guest_token, nickname, persona, strategy, cap, updated}`
- 同じ `guest_token`(member は同じ会員)なら締切まで上書き(`updated: true`)。10 種(下の「買い手 AI のキャラ」)以外の `persona` は `standard`。3 種以外・未指定の `strategy` は `normal`(ふつう)
- `strategy` はせりふの演出だけに使う:Gemini には参加者ごとに戦略を渡し(攻め=序盤から強気、控えめ=手の内を見せない言い回し)、定型文では前置き(「攻めきった!」「手の内はここまで。」など)を付ける。部屋の GET の `participants[]` には出さない(手の内)。実況(`commentary`)では戦略の名前と言い換え(`STRATEGY_WORDS`:攻め・控えめ・戦略・強気・手の内 など)を使わせず、あれば定型文にする(本人のひとことの口調ににじむのはそのまま)。仕込みの 3 人は執事=控えめ・大阪=攻め・マニア=ふつう
- 締切後は 409 `auction_closed`。締めと同時に届いて、締めが先に通った入札も 409 `auction_closed`(200 を返したのに結果に入らない、を起こさない。入札を書く直前に部屋の行へ書き込みをかけて、締めと順番を付ける)。
  満員(60 人。仕込みの 3 人を含む)は 409 `room_full`。同じ会員の 2 本目(同時に届いたもの)は 409 `duplicate_bid`(DB の UNIQUE `(auction_id, user_id)`)
- ニックネーム・ひとことは、悪口と個人情報(メールアドレス・電話番号など)だけを 422 `prohibited` で弾く(出品禁止物の規則は使わない。「子猫のために!」は通る)。ひらがなの「しね」「ころす」とカタカナの「バカ」は、前後がひらがな(バカはカタカナ)なら別の言葉の一部として通す(「安いしね」「わたしね」「よしね」「バカンス」は通る。「しね」「お前しね」「しねよ」「ぶっころす」「バカヤロー」は弾く)
- 回数制限:人ごと(会員はログインの人、ゲストは `guest_token`)に 1 分 15 回、同じ IP からは 1 分 300 回まで(超えると 429 `rate_limited`。IP は `X-Forwarded-For` の最後の値)。会場の Wi-Fi で全員が同じ IP に見えても止まらないように、IP ごとの上限を広くしてある。`guest_token` を持たない初めての入札(新しい席)は、IP ごとに 1 分 60 回まで(1 台が数秒で席を全部取るのを遅らせる。会場の全員が同じ IP でも満員まで入れる数)
- member:未ログインは 401、部屋を作った本人は 403 `own_auction`

### `GET /auctions/{join_code}/me`(ヘッダー `X-Auction-Token: <guest_token>` か、会員の Authorization)
`{joined, bid_id, nickname, persona, strategy, my_cap, status, won, final_price, saved_yen, dropped_at_price, can_purchase, item_id, what_if}`
- `saved_yen` = 自分の上限 − 落札額(勝者だけ)。`dropped_at_price` は降りた価格(負けた人だけ)
- `what_if`(2026-12-12 追加。締めたあとだけ。締める前は null):「もし上限を別の額にしていたら」。
  `{my_cap, won, sold, final_price, rows: [{cap, kind, pay, pay_max, is_mine}]}`。`rows` は 3〜4 行(自分の上限・その下・落札額・その上。100 円単位・安い順)。
  `kind` は `win`(勝ち・`pay` を払う)/`lose`(負け・払いなし)/`tie`(落札額 = 2 番目の上限と同額。先に入れた人が勝ち)/`unknown`(勝った人の上限・最低落札価格しだい。勝てたら `pay`〜`pay_max` を払う)。
  **作り方:本人がもう知っている値(自分の上限・勝ったか・落札額・結果に出ている `second_highest_cap`)だけから作る**(`auction_rule.what_if`)。ほかの人の上限と最低落札価格は渡さない。
  そのため勝った人の上限・最低落札価格しだいの行は「境目の額」を出さず `unknown` と言う(負けた人に「¥◯◯ 以上なら勝ち」を出すと、勝った人の上限が分かるため)。
  `tests/test_auction_what_if.py` が、言い切った行は入れ直して規則で決め直した結果と一致すること・秘密の値だけが違う世界で `what_if` が同じこと(推測できないこと)を総当たりで確かめる。部屋の GET(大画面)には出ない
- 入札していなければ `{"joined": false, "status": …}`
- `can_purchase`:member の部屋で落札し、商品がまだ売れていないとき true。締めたときに **承諾済みの offers(落札額)** を作ってあるので、
  既存の `POST /items/{id}/purchase` がそのまま落札額で通る(guest の部屋ではお金は動かず、offers も作らない)

### `POST /auctions/{join_code}/close-now`(認証必須・部屋を作った本人だけ)
締切を今にして締め、`GET /auctions/{join_code}` と同じ形を返す。ほかの人は 403 `not_creator`。

## 決まり
- 購入価格はサーバーが決める:購入者に accepted の Offer があればその amount、なければ item.price。
- ID(UUID)・created_at はサーバーのモデル生成関数が作る。クライアントから受け取らない。
- `source: "fallback"` は Gemini のキーが無い/失敗したときの決め打ち応答(画面に「AI 未接続」と出す)。
- AI 同士の価格交渉の合意額は、サーバーの規則が決める。クライアントが送るのは自分の限度額(min_price / max_price)だけ。

## 買い手 AI のキャラ(persona。2026-12-12)
`POST /items/{id}/auto-negotiate` の入力に `persona` を足せる。**変わるのは買い手 AI のせりふの口調だけ**で、各往復の提示額・合意額・成立するかは 1 円も変わらない。

| persona | 表示名 | 口調 |
|---|---|---|
| `standard` | 標準(おまかせ) | 今までどおりの丁寧な口調(省略したときもこれ) |
| `osaka` | 大阪のおばちゃん | 陽気な関西弁(「ほな、もう一声まけてえな」) |
| `butler` | ていねいな執事 | 上品な執事口調(「◯◯にてお譲りいただけますと幸いでございます」) |
| `direct` | 熱血マニア | 短く情熱的(「これずっと探してたんです」) |
| `kyoto` | 京都のはんなり女将 | やわらかい京ことば(「ほな、{金額}ではいかがどすやろ」)。2026-12-12 追加 |
| `edokko` | 江戸っ子の大将 | 威勢のいいべらんめえ口調。下品にしない(「ちょいと上げて、{金額}でどうでい」)。2026-12-12 追加 |
| `samurai` | 義理堅い武士 | 「〜でござる」(「{金額}にていかがでござろう。約束は必ず守るでござる」)。2026-12-12 追加 |
| `gyaru` | 元気なギャル | 明るい若者言葉(「じゃあ、{金額}でどうかな〜」)。2026-12-12 追加 |
| `analyst` | 冷静なアナリスト | 提示額と前の往復からの動きだけを根拠に淡々と(「提示を上げて差を縮めます」)。相場など渡していない根拠は言わせない。2026-12-12 追加 |
| `neko` | のんびり猫 | 語尾に「にゃ」(「じゃあ、{金額}でどうかにゃ」)。2026-12-12 追加 |

- 同じ 10 種を AI ライブ競り(`POST /auctions/{join_code}/bids` の `persona`)でも選べる。降りる・落札のひとことの定型文(Gemini が使えないとき)と、Gemini に渡すキャラの説明は `app/services/auction_ai.py`

- 知らない値・文字列でない値は `standard` として扱う(422 にしない)。返り値の `persona` は扱った値
- 金額を決める規則(`negotiation_rule.negotiate`)には persona を渡さない(`app/services/auto_negotiation.py`)。テスト:`tests/test_auto_negotiation.py` の
  `test_persona_never_changes_a_single_yen`(同じ乱数の種で全 10 種を流し、各往復の提示額・合意額・結果が全部同じ)
- Gemini には、`standard` 以外のとき口調の指示を 1 文だけ足す。`standard` のプロンプト・定型文は、キャラを足す前と 1 字も同じ(`test_persona_prompt_only_adds_one_tone_sentence`)
- 限度を言わせない検査(売り手は下限を、買い手は上限を言わない)は、どのキャラでも同じ。キャラの定型文もこの検査を通る(`test_persona_lines_pass_the_same_guards_as_standard`)
- 売り手のせりふはキャラで変わらない

## 進め方(pace。2026-12-12)
`POST /items/{id}/auto-negotiate`・`POST /ai/negotiation-preview` の入力に `pace` を足せる。キャラ(口調だけ)と違い、**金額の規則に渡す**(買い手が自分で選ぶ、公開した計算の決まりの違い。Gemini は金額を決めない)。

| pace | 表示名 | 1〜3 往復目に上限の手前のどこまで上げるか | 4 往復目の合意額の位置(0 = 最低価格、1 = 上の端) |
|---|---|---|---|
| `quick` | 早くまとめる | 85% | 35〜95% |
| `balanced` | バランス | 60% | 15〜85% |

- 省略・知らない値は `balanced`(422 にしない)。`balanced` は進め方を足す前と 1 円も変わらない(`tests/test_negotiation_pace.py`)
- どの進め方でも同じ:最大 4 往復、合意するかどうかは「上限 >= 最低価格」だけで決まる、売り手の AI の提示の出し方(同じ乱数の種なら同じ提示)、上限そのものは出さない
- 「じっくり」(買い手が得をする向き)は無い。最低価格を言い当てられる割合が上がるため(negotiation_report.md の「進め方」)。`patient` などの知らない値は `balanced`
- 売り手(出品者)は選べない。売り手の提示の出し方を変えると、最低価格の漏れ方が進め方ごとに変わるため
- 数字(進め方ごとの取り分・往復の数・言い当てられる割合)は [negotiation_report.md](negotiation_report.md) の「進め方」

## AI 専属店員(`POST /items/{id}/ai-clerk`。2026-12-12)
ログインなし。商品ページで、出品者の代わりに AI が商品を紹介し、買い手の質問に即答する(出品者にコメントで聞く気まずさ・返信待ちをなくす)。

入力:
```json
{"mode": "qa", "question": "この価格はお得ですか？"}
```
- `mode`: `qa`(質問に即答。`question` 必須、空なら 422 code=question_required)| `pitch`(実演販売のひとこと。`question` は空でよい)。既定は `qa`
- `question`: 200 字まで(超えると標準の 422)

返り値 200:
```json
{
  "reply": "店員の返答テキスト",
  "highlights": ["ブランド:Nike", "状態:目立った傷や汚れなし", "AI 相場予測:¥3,400"],
  "disclaimer": "商品の説明と価格予測モデルをもとに AI 専属店員が回答しています（出品者の最低価格は知りません）。",
  "source": "gemini"
}
```
- `source`: `gemini` | `fallback`(Gemini が使えない・6 秒で返らない・返事が検査に通らない・値段の相談や答えられない質問)
- 材料は、だれでも見られる商品の情報(商品名・説明・カテゴリ・状態・出品価格・ブランド・販売状況)と、価格予測モデルの目安(目安額・よくある幅・根拠)だけ。
  **出品者の最低価格(`min_price`)は、プロンプトにも返り値にも入らない**(`app/services/ai_clerk.py` の `PublicItem` に項目が無い。テスト `tests/test_ai_clerk.py`)
- 値段の相談(「最低価格は?」「いくらまで値下げできる?」「まけて」)には Gemini を呼ばず、「店員は最低価格を知らされていない。値段の相談は AI 交渉(公開の規則)へ」と決まった文で答える
- 悪口・個人情報の聞き出し・出品禁止物の言葉が入った質問には、決まった文で「お答えできません」と返す
- Gemini の返事は、次のどれかが入っていたら使わず定型文にする:値下げの約束・最低価格に触れる言い方・渡していない金額、
  店員にできない約束(「出品者に確認いたします」「少々お待ちください」「後ほどご連絡します」など)、
  商品の情報(商品名・説明・状態・ブランド)に無い誇張(「大人気」「極上」「激レア」「プレミア」「新品同様」「最高品質」など)。
  説明・状態の表示に無い状態の断定(「傷や汚れなし」「動作確認済み」「美品」など。状態は表示をそのまま使う)。
  分からないことは「商品説明に書かれていません。購入前に確かめたいことは、「価格交渉する」のメッセージ欄で出品者に聞けます。」の形で案内する
- Gemini の返事は検査してから使う:値下げの約束・最低価格に触れる言い方・プロンプトに渡していない金額が入っていたら使わず、定型文にする
- 商品説明に書いていないことは「商品説明に記載がないため確認が必要です」と答える(Gemini にもそう指示し、定型文もそう答える)
- 回数の制限:人ごと(ログインしていればその人、していなければ IP + 商品)に 1 分 12 回、IP ごとに 1 分 300 回まで(超えると 429 code=too_many_clerk_requests)。サーバーのメモリで数える(インスタンスごと)。
  会場の Wi-Fi で全員が同じ IP に見えても、発表者の画面が止まらないようにするため
- 無い商品は 404 code=item_not_found


## AI インタビュー(`POST /ai/story`。2026-12-12)

出品者が決まった質問に答えると、Gemini が**答えにある事実だけ**で 3〜5 文の紹介文(「出品者に聞きました」)を書く。ログイン必須。DB は変えない(出品者が承認したときだけ、画面が出品フォームの「商品の説明」の末尾に足す)。

決まった質問(画面の `src/api/assist.ts` の `STORY_QUESTIONS` と同じ id・同じ文字列。`app/services/ai_story.py` の `QUESTIONS`):

| id | label | 質問の文 |
|---|---|---|
| `why` | 入手のきっかけ | どこで・なぜ手に入れましたか? |
| `use` | 使い方・よかった点 | どんなふうに使いましたか? よかったところは? |
| `weak` | 気になる点 | 使ってわかった気になる点・弱点はありますか? |
| `pass` | 手放す理由 | 手放す理由と、次に使う人へひとことお願いします。 |
| `extra` | AI からの深掘りの質問 | (前の返事の `follow_ups[0].text`) |
| `extra2` | AI からの深掘りの質問 2 | (前の返事の `follow_ups[1].text`) |

入力:
```json
{
  "title": "ニコン FM2 フィルムカメラ", "category": "Electronics", "condition": "Good", "brand": "Nikon",
  "answers": [{"id": "why", "text": "大学の写真サークルに入ったときに先輩から譲ってもらった"},
              {"id": "weak", "text": "露出計が少しずれるので、明るい所では1段暗めに撮っていた"}],
  "extra_question": null
}
```
- `title` 1〜100 字(必須)。`category` 80 字・`condition` 40 字・`brand` 80 字まで(null 可)
- `answers` 1〜6 件。`id` は上の 6 つのどれかで重複しない。`text` は 0〜300 字。空でない答えが 1 つも無ければ 422
- `extra_question`:`answers` に `extra` があるときだけ必須(1〜80 字)。`extra_question2`:`answers` に `extra2` があるときだけ必須(1〜80 字。2026-12-12 追加、省略可)
- 上に無い項目(`min_price`・`max_price`・`price` など)は 422(`extra="forbid"`)。**出品者の最低価格はこの機能に入らない**
- 未ログインは 401

返り値 200:
```json
{
  "sentences": [{"text": "大学の写真サークルに入ったとき、先輩から譲ってもらったカメラだそうです。", "from": ["why"]},
                {"text": "露出計が少しずれるため、明るい所では1段暗めに撮っていたそうです。", "from": ["weak"]}],
  "story": "大学の写真サークルに入ったとき、…撮っていたそうです。",
  "follow_up": {"text": "「学園祭」ではどんなものを撮りましたか?"},
  "follow_ups": [{"text": "「学園祭」ではどんなものを撮りましたか?", "source": "gemini"},
                 {"text": "露出計のずれは、どんな場面で気になりましたか?", "source": "gemini"}],
  "dropped": 1, "excluded_money": false, "excluded_contact": false, "source": "gemini"
}
```
- `sentences[].from`:その文の根拠にした答えの id(1 つ以上)
- `story`:`gemini` は文を改行なしでつないだもの。`fallback` は「・label:答え」の行を改行でつないだもの。400 字まで(超えるときは `weak` の文を残し、ほかの文を後ろから外す)。最大 6 文
- `follow_ups`:深掘りの質問 0〜2 個(2026-12-12 追加)。Gemini が答えの中の具体的な言葉を「」で引いて、品の種類に合わせて作る(`source: "gemini"`)。
  品の種類は商品名の言葉(参考書・赤本・シャツ・イヤホン など)を先に見て、無ければカテゴリで決める(`item_kind`。exam / books / clothes / electronics / hobby / sports / other)。
  種類ごとの観点(参考書なら「どの単元で役に立ったか・書き込みや付箋」、服なら「どんな場面で着たか・サイズ感・着心地」)をプロンプトに入れる。
  値段・個人情報・連絡先を聞く質問、「」で引いた言葉が答えに無い質問は捨てる。
  Gemini が使えない・12 秒で返らない・使える質問が 1 つも無いときは、品の種類ごとの決まった質問 2 つ(`DEEP_DIVE_TEMPLATES`、`source: "template"`)。
  `extra` か `extra2` にもう答えているときは必ず `[]`(深掘りは 1 回だけ)
- `follow_up`:`follow_ups` の最初の 1 つか null(前の形。古い画面のため残す)
- `dropped`:サーバーの検査で捨てた文の数(6 文・400 字に収めるために外した文も含む)
- `excluded_money` / `excluded_contact`:答えに金額/連絡先があり、Gemini に渡す前に「(金額)」「(連絡先)」に置き換えたとき true。
  金額 = ¥・$・円・ドル・yen・USD の付いた数字、円の付かない「3万」「3万5千」「二万」、値段の言葉の近くの 3 桁以上の数字(「定価は12000」「5000で買った」)。
  連絡先 = 電話(区切りがハイフン・空白・「ー」・点、+81 も)・メール・URL・ドメイン・@アカウント・LINE やインスタの ID。
  安全な側に倒しているので、「1万回」のような値段でない数字も伏せることがある
- `source`:`gemini`(Gemini が書き、検査を通った文だけ)| `fallback`(Gemini が使えない・12 秒で返らない・形が違う・検査で全部落ちた。AI は文を書いておらず、答え(伏せた後)を原文のまま並べる)
- 紹介文と深掘りの質問は Gemini への 1 回の問い合わせでまとめて作る(続けて 2 回は呼ばない)。同じ問い合わせが 2〜5 秒で返る回と 10〜15 秒かかる回があるため、
  返らなければ 3・5.5・8 秒に同じ問い合わせを重ねて出し、先に返った 1 本を使う(`STORY_HEDGE_AT`)。最初の 1 本から 12 秒で打ち切る。
  走っている問い合わせが全部すぐ失敗しても、残りの時刻には出し直す。1 回の最大は 4 本。インタビュー専用のスレッドの池(16 本)で走らせ、答えが返った・打ち切ったときは、まだ始まっていない問い合わせを取り消す(走っているものは結果を捨てる)。
  画面は 18 秒(12 秒+通信の余裕)で打ち切り、答え(金額・連絡先を伏せた後)をそのまま並べる

サーバーの検査(1 つでも当たった文は捨てる。`app/services/ai_story.py` の `guard`):
1. 文字列でない・空・80 字を超える 2. `from` が空・知らない id・答えが空の id 3. 金額の形か「円・値段・価格・金額・値下げ・割引・相場」
4. 連絡先の形か「(連絡先)」 5. 根拠の答えに無い数字 6. 根拠の答え・商品名・ブランドに無い英字の語(2 字以上) 7. 同じくカタカナ語(3 字以上)
8. 根拠の答えに無い誇張の語(大人気・人気・極上・最高・激レア・レア・希少・入手困難・プレミア・新品同様・限定・超美品・お買い得・お得・おすすめ) 9. すでに残した文と同じ文
10. 答えに無い断定:傷・汚れ/きれいさ(美品・新品・未使用)/付属品・保証(箱・説明書・保証・純正)/来歴(形見・祖父など)/扱い方(大切・保管)/動作(動作・正常・問題なく)/期間・回数。
    文にその組の語があれば、同じ組の語が根拠の答えにあるときだけ通す(`CLAIM_GROUPS`) 11. `weak` を根拠にした文で、弱点を打ち消す・やわらげる言い方(気にならない・支障ない・問題ない など)が `weak` の答えに無い
- カタカナ語は 2 字から見る(キズ・サビ・プロ)。LINE・インスタ・@ など連絡の手段に触れる文も捨てる
- 気になる点(`weak`)に答えがあるのに、その**中身**が残った文に入っていなければ(`weak` の答えの 2 文字の組の半分以上が紹介文に無ければ)、「気になる点(出品者の言葉):<答え>」を最後に足す。`from` の札だけでは判定しない
- 機械で捕まえられない作り足し(答えに無い言い回し)は残りうる。出品者が文を 1 つずつ消せ、承認したときだけ説明欄に入る
- ログに答えの中身は出さない(件数と所要時間だけ)

## 写真でまとめて査定(`POST /ai/appraise-photo`・`POST /ai/bundle-price`。2026-12-12)
机や箱の写真 1 枚から、写っている品(最大 6 品)を見つけて、出品の候補にする。出品は「N 点セット」の 1 件として既存の `POST /items` で出す(DB は変えない)。そのあとは既存の AI 交渉・ライブ競りにそのまま乗る。

役割の分け方:
- Gemini は「写真に写った品を見つけて、名前・カテゴリ・状態・ブランド・枠を付ける」だけ。**値段は Gemini に出させない**(プロンプトで「値段・相場・価値は書かない」と指示し、答えに値段の項目があっても使わない)
- 品ごとの目安額は独自の価格予測モデル(`ml_gateway.predict_price`。`POST /ai/price` と同じもの)
- セット価格は公開の規則(`app/services/bundle_rule.py`)。最終の出品価格は出品者が決める
- 出品者の最低価格(`min_price`)は、どちらの窓口の入力にも出力にも項目が無い

### `POST /ai/appraise-photo`(ログイン必須)
入力:
```json
{"image_id": "POST /images が返した id"}
```
- 上に無い項目は 422。写真が無い id は 404 code=image_not_found

返り値 200(読み取れたとき):
```json
{
  "available": true,
  "source": "gemini",
  "reason": null,
  "items": [
    {
      "index": 1,
      "title": "ニコン フィルムカメラ",
      "title_en": "Nikon film camera",
      "category": "Electronics",
      "condition": "Good",
      "brand": "Nikon",
      "box": [120, 80, 560, 430],
      "estimate": {"available": true, "predicted_price": 6800, "low": 4500, "high": 9000, "currency": "JPY", "basis": [], "model": {}}
    }
  ],
  "excluded_count": 0,
  "bundle": null,
  "bundle_note": "2点以上の品が見つかったときにセット価格を出します",
  "data_note": "目安は、米国メルカリの 2023 年 5 月の取引で学習した独自の価格予測モデルの値を、1 ドル = 150 円で換算したものです。日本の相場ではありません。"
}
```
- `items`:最大 6 件。`index` は 1 から(写真の札の番号)
- `title`:100 字まで(改行・タブは空白に)。`title_en`:ASCII に落とした英語名(`Pokémon` → `Pokemon`、曲がった引用符・ダッシュ・全角英数字も直す。英字が残らなければ null)
- 商品名(`title`・`title_en`)に金額らしい文字(`¥`・`$`・数字の直後の「円」「万」「ドル」・「相場」「価格」「定価」・`worth`・`price`・`USD`・`yen` など)があれば、その品は使わない(値段は Gemini に出させない)。全部が当たれば `no_items`
- `box`:`[ymin, xmin, ymax, xmax]`。写真の高さ・幅を 1000 としたときの 0〜1000 の整数。長さ 4 の数・範囲内・`ymin < ymax` かつ `xmin < xmax`・面積が全体の 0.5% 以上でなければ null(画面は札を出さず一覧だけにする)
- `category` / `condition`:`GET /categories` の選択肢にある値か null。`brand`:80 字まで、無ければ null。金額らしい文字・URL・メール・`@` があれば null
- `estimate`:`POST /ai/price` と同じ形。予測モデルには `title_en` を渡す(ASCII だけなので英訳の Gemini は呼ばれない)
  - 次の品は予測モデルを呼ばず `available: false`(目安を出せない):`title_en` が null(日本語名を渡すと英訳で Gemini が品ごとに走り、15 秒の枠を超えるため)/`category` も `brand` も null(名前だけでは、手がかりの無い全体の基準値になるため)。モデルが使えないときも同じ
- `excluded_count`:出品禁止物のキーワード規則(`ai.check_rules`。`title`・`title_en`・`brand` を見る)に当たって外した品の数(出品のときの審査 `POST /ai/check` は別に走る)。金額らしい文字で外した品は数えない
- `bundle`:下の `POST /ai/bundle-price` と同じ形か null。null の理由は `bundle_note`:
  品が 1 つだけ →「2点以上の品が見つかったときにセット価格を出します」/目安が出ない品が 1 つでもある →「目安が出ない品があるため、セット価格は出していません」
- `data_note`:固定の文。画面は目安額の近くに必ず出す

返り値 200(読み取れなかったとき。品も値段も作らない):
```json
{"available": false, "source": "fallback", "reason": "no_answer", "items": [], "excluded_count": 0,
 "bundle": null, "bundle_note": null, "data_note": "(上と同じ文)"}
```
- `reason`:`no_gemini` = Gemini が設定されていない/`no_answer` = 15 秒で返らない・形が違う/`no_items` = 品が 1 つも見つからない(全部が禁止物だった場合も。このとき `excluded_count` は外した数)
- Gemini の呼び出しは 1 回(3 秒を過ぎると同じ問い合わせをもう 1 本出し、先に返った方を使う。最初から 15 秒であきらめる)。査定の中では英訳を呼ばないので、全体もこの 15 秒に収まる

### `POST /ai/bundle-price`(ログイン必須。AI を使わない純粋な規則)
画面は、出品者が品のチェックを変えるたびにこれを呼ぶ(規則を画面に二重に書かない)。

入力:
```json
{"prices": [6800, 2400, 1500]}
```
- 2〜10 件。どれも 1〜9,999,999 の整数(`"5000"` や `5000.0` は 422)。上に無い項目も 422

返り値 200:
```json
{
  "count": 3,
  "sum": 10700,
  "discount_rate": 0.08,
  "price": 9800,
  "discount": 900,
  "rule_text": "セット価格 = 単品の目安の合計 ×(1 − 割引率)。割引率は 2 点 5%・3 点 8%・4 点以上 10%。100 円未満は切り捨て。300 円より下にはしない。",
  "mixed_warning": true,
  "mixed_note": "値段の差が大きい品が混ざっています。高い品は単品で出すほうがよい場合があります。"
}
```
規則(整数だけで計算する):
- 割引の % は 2 点 = 5、3 点 = 8、4 点以上 = 10
- `price = (sum × (100 − %) ÷ 100 の切り捨て) を 100 円未満切り捨て`。300 未満になるときは 300。ただし `sum` が 300 未満なら `price` と `discount` は null(セットが単品の合計より高くならないように)
- `discount = sum − price`
- `mixed_warning`:いちばん高い品がいちばん安い品の 4 倍以上なら true(そのときだけ `mixed_note` に文、false なら null)
- 割引の率と 4 倍の線は、データで決めた値ではない(変えてよい)
- テスト:`tests/test_bundle_rule.py`、`tests/test_ai_appraisal.py`

## ジャンル特集と期間限定の特集(2026-12-12)

常設の 10 ジャンル(`kawaii` `retro` `outdoor` `oshi` `study` `minimal` `street` `wa` `gadget` `furugi`)は、
商品名 → 説明 → カテゴリの順に、ジャンルごとの言葉が出てくるかで分ける(`app/services/genres.py`。Gemini は呼ばない)。
1 つの商品が複数のジャンルに入ってよい。根拠は `genre_reason: {"source": "title"|"description"|"category"|"feature", "word": "…"}`。

期間限定の特集は 2 種類。どちらも `starts_on`〜`ends_on`(日本時間の日付、両端をふくむ)のあいだだけ一覧に出る。
- `kind: "season"`:季節の定義(年末の大掃除・冬のギフト・新生活・夏フェス)。毎年同じ期間。
- `kind: "trend"`:Gemini に Google 検索(根拠づけ)で今の流行を調べさせたもの。調べた日から 7 日。半日ごとに裏で作り直す。
  出典の URL(`sources`)か、Gemini が実際に検索した言葉(`queries`)のどちらも無い回は作らない。Gemini 未接続なら出さない。

### `GET /genres`(認証なし)
```json
{"genres": [{"slug": "kawaii", "count": 12}, …10 件],
 "limited": [{"id": "trend-20261212-0", "kind": "trend", "title": "…", "lead": "…", "starts_on": "2026-12-12", "ends_on": "2026-12-19",
              "words": ["…"], "basis": "AI(Gemini)が Google 検索で調べた流行", "sources": [{"title": "…", "uri": "…"}],
              "queries": ["…"], "researched_at": "2026-12-12T14:33+09:00", "count": 3}],
 "trend_status": "ready" | "pending" | "unavailable"}
```
`pending` = いま裏で調べている(初回は 20〜30 秒)。少しあとで読み直すと `limited` に流行の特集が入る。

### `GET /genres/{slug}/items?limit=&offset=`(認証なし)
`{"items": [ItemSummary + "genre_reason"], "total": n}`。知らない slug は 404 `genre_not_found`。

### `GET /features/{id}/items?limit=&offset=`(認証なし)
`{"items": [...], "total": n, "feature": {期間限定の特集 1 件}}`。期間が終わった・知らない id は 404 `feature_not_found`。
