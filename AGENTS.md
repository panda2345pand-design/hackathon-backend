# AGENTS.md — Nego(UTTC ハッカソン)backend

どのエージェント(Claude Code / Codex / ほか)も、作業の前にこのファイルを読む。Claude Code は CLAUDE.md からここを読み込む。
対になるリポジトリ:`/Users/fugamizutani/uttc/hackathon-frontend`(同じ規則の AGENTS.md がある。Orca の worktree は `~/orca/workspaces/` 以下にできるので、相対パスで探さない)。

## 1. このアプリ

- 次世代フリマアプリ「Nego」。UTTC 10期 AIコースの個人戦ハッカソン。**Demo Day は 2026-12-12 15:00**。それより後に効く作業はしない。
- 提出物 = 個人リポジトリのリンク + 公開先のリンク(本番が動いていることが前提)。
- 本番:API https://hackathon-backend-651327414604.asia-northeast1.run.app(Cloud Run + Cloud SQL)/画面 https://hackathon-frontend-smoky-xi.vercel.app
- 設計の正本は保管庫 `/Users/Shared/Obsidian_Vault/05_インターン/UTTC/ハッカソン/設計書.md` と `要件定義書.md`。**4層の分け方・ID の作り方・API の形は設計書に合わせ、勝手に変えない**。変えたほうがよいと思ったら、変えずに理由を書いて止まる。

## 2. 振り分け(指揮役が決める)

指揮役 = 人と話している Claude(Opus 5.5)。作業を切り出し、担当を選び、結果を確かめ、main にまとめる。

| 担当 | 任せる作業 |
| --- | --- |
| Claude Fable 5.2(effort high) | 複数モジュールにまたがる設計、2回直して解けないバグ、認証・権限・秘密の扱い |
| Claude Opus 5.5(effort high) | ふつうの機能追加、既存のやり方に沿った改修、バグ修正、リファクタリング |
| Claude Sonnet 5.5(effort medium) | 定型の設定変更、軽いスクリプト、デプロイの準備(実行はしない) |
| 指揮役が自分で | 1〜2 コマンドで済む確認(起動確認・単発コマンド・ファイル確認)。ワーカーは起動しない |
| Codex | 別の目でのレビュー。実装した担当とは別の製品がレビューする。2026-12-07 時点で使用量 88%(ChatGPT Plus)なので、大事な変更だけに使う |
| Antigravity(agy、Gemini) | **日本語監修**(画面の文言・エラーメッセージ・README・発表資料の日本語が自然か、フリマで見慣れた言い方か)と、Codex と並べた別ベンダーのレビュー。ふうたの契約は Google AI Plus(学生)なので、使えるのは Gemini 4 Hydrogen・週ごとの無料枠だけ(Neon は Pro 以上)。枠を使い切ったら止まって指揮役に言う |
| 有料ツール(Cursor・Devin・Grok など) | 使わない。上の担当で足りないと指揮役が判断したときだけ、理由と費用を書いてふうたに聞く |

### pstack(Claude Code の担当だけ)

- Claude Code には pstack(Poteto 作のスキル集、`/pstack:<名前>`)が入っている。Claude の担当は、変更を伴う作業を `/pstack:poteto-mode` の進め方で行う(依頼の種類→プレイブック→手順を To-do に写す→完了の証拠)。
- 子エージェントを起動するときは、最初の1行に `Read /Users/fugamizutani/.claude/plugins/cache/cursor-plugins/pstack/0.15.51/skills/poteto-mode/worker.md before anything else.` を入れる。
- **worker.md の上書き**(このリポジトリでは、worker.md より次を優先する):`git push` しない、GitHub に PR を作らない(ローカルのブランチで終え、指揮役が main にまとめる)、本番デプロイしない。
- よく使うもの:バグ修正=Bug fix プレイブック(元の経路で失敗→成功を見せる)、影響範囲=`/pstack:blast-radius`、別の目のレビュー=`/pstack:interrogate`(3席のうち別ベンダー席は Orca の Codex / Antigravity ワーカーに渡す。指摘は再現コマンドを親が自分で流して確かめたものだけ残す)、長い作業の記録=`/pstack:show-me-your-work`。
- Codex と Antigravity にも pstack の原則24個と blast-radius・tdd・show-me-your-work を入れた(2026-12-07。Codex は `~/.codex/skills`、Antigravity は `~/.gemini/config/skills`。Codex で見えることを確認、Antigravity は枠切れで未確認)。poteto-mode・interrogate など Claude の子エージェント前提のものは入れていない。同じ考え方(証拠がなければ完了ではない/書いた本人に採点させない)はこの AGENTS.md の3章でも守る。

## 3. 全担当で同じ決まり

1. **1タスク = 1 worktree**(Orca がタスクごとに作る。ブランチ名も Orca が付ける)。main で直接作業しない。終わったら指揮役が main にまとめる。
2. **画面の確認は Orca 内蔵ブラウザ**で行う。使えないときは別のブラウザに逃げず、そう報告する。
3. **実装とレビューを分ける**。実装は Claude Code、レビューは Codex(Orca のワーカー)。レビューの指摘は、直したか・直さない理由を最終報告に書く。
4. **完了の条件**(全部通るまで「できた」と言わない):
   - `.venv/bin/python -m pytest -q` が全件 pass(件数を報告に書く)
   - 変えた API は `docs/api.md` と README の該当箇所も直す
   - 画面に関わる変更は、frontend 側で `npm test`・`npm run lint`・`npm run typecheck` も通す
5. **人の OK が要る操作(してはいけない)**:`git push`、本番デプロイ(Cloud Run / Vercel)、Cloud SQL の本番データの変更、マイグレーションの本番適用、鍵・認証情報の読み書き、費用が出る操作、外部への投稿。ここまで来たら止まって、指揮役に「何を・なぜ」を返す。
6. **人に聞く(止まる)とき**:設計書と違う形にしたいとき、仕様が決まっていないとき、デモの見え方が大きく変わるとき。
7. **秘密**:`.env`・`~/uttc/secrets/` の中身を表示しない、コミットしない、ログに出さない。
8. **書き方**:コミットメッセージ・コメント・画面の文言は日本語。既存の文体(「〜する」「〜を直す」)に合わせる。コミットの末尾に `Co-Authored-By:` 行を付ける。
9. **最終報告**(担当→指揮役):何を変えたか/なぜ/テスト結果(件数)/確かめていないこと/人の判断が要ること。確かめたことと推測を分けて書く。ふうた(作者)が Demo Day の質疑で自分の言葉で答えられるよう、「なぜこうしたか」を必ず1〜3行入れる。

## 4. backend の動かし方

- Python 仮想環境:`.venv`(Orca の worktree では元の checkout の `.venv` を共有する。依存を足すときは指揮役に言う)
- テスト:`.venv/bin/python -m pytest -q`(SQLite と `AUTH_MODE=dev`、Gemini のキーなしで動く)
- ローカル起動:`.venv/bin/uvicorn app.main:app --reload --port <空いている番号>`(8000 はほかの worktree が使っていることがある。`orca ports --json` で確かめる)
- 層:routers → services → repositories → models(README の「層」の節)。外部 API(Gemini)と学習済みモデルの呼び出しは services に置く。
- 学習データ `data/` は元の checkout と共有。学習し直しは指揮役の OK のあと。
