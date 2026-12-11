"""設定。環境変数(.env)から読む。鍵の値はここに書かない。"""
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "sqlite:///./local.db"
    # dev = 「dev:<uid>」というトークンを受け付ける(ローカルとテスト用)。firebase = Firebase の ID トークンを検証する(本番)
    auth_mode: str = "dev"
    firebase_project_id: str = "uttc-class10-react"
    # Gemini:API キー(Google AI Studio)か、Vertex AI(Cloud Run のサービスアカウント)のどちらか
    gemini_api_key: str = ""
    gemini_use_vertex: bool = False
    gemini_project: str = ""
    gemini_location: str = "global"
    gemini_model: str = "gemini-3.8-flash"
    cors_origins: str = "http://localhost:5173"
    # Vercel はデプロイごとに URL が変わるので、正規表現でも許可できるようにする(例 https://hackathon-frontend.*\.vercel\.app)
    cors_origin_regex: str = ""
    # true のとき、起動時に商品が1件も無ければデモデータを入れる(Cloud SQL につなぐまでの仮の対応。コンテナ内の SQLite は再起動で消えるため)
    seed_on_empty: bool = False
    # false のとき、起動時にマイグレーション(alembic upgrade head)を流さない。既定は true(今までどおり)。
    # 0003 を巻き戻すとき(rollback_0003.md)、DB を 0002 に戻したあとで新しいコードのインスタンスが起動しても、
    # 0003 を当て直さないようにするため(最終 BE レビュー 5-2)
    run_migrations_on_startup: bool = True
    # 写真の URL(https://<ここ>/images/<id>)の先頭に使う、このバックエンドの公開 URL。
    # Cloud Run はプロキシの後ろで動くので、リクエストから読める URL が http:// になることがある。本番ではここに https:// の URL を入れる。
    # 空なら、リクエストが届いた URL を使う(ローカル用)
    public_base_url: str = ""
    # ライブ競りの本番購入モード(mode=member。落札額で承諾済みの交渉を作り、購入できる)を使うか。
    # Demo Day は体験モード(guest)だけにする(BE レビュー指摘 2・12・14:落札額が出品価格を超える・先の合意と二重になる・
    # 途中で売れたときの扱いが決まっていない)。false のとき member の部屋づくりは 422。true にすると今の動きに戻る
    auction_member_mode: bool = False

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


settings = Settings()
