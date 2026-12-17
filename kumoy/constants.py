"""
プロジェクト全体で使用する定数を管理するモジュール
"""

# プラグイン名・プロバイダ名
PLUGIN_NAME = "Kumoy"

# ログメッセージのカテゴリ名（QgsMessageLogで使用）
LOG_CATEGORY = PLUGIN_NAME

# ブラウザパネルのルートパス
BROWSER_ROOT_PATH = "kumoy:/"

# データプロバイダー関連
DATA_PROVIDER_KEY = "kumoy"
DATA_PROVIDER_DESCRIPTION = "Kumoy Data Provider"

# ラスタ用は別プロバイダキーにする。QGIS は同一キーのプロバイダを
# ベクタ／ラスタどちらかに紐づけるため、ベクタの "kumoy" と分けることで
# それぞれのメタデータを単一責務に保つ。
RASTER_DATA_PROVIDER_KEY = "kumoyraster"
RASTER_DATA_PROVIDER_DESCRIPTION = "Kumoy Raster Data Provider"

# 各種名称の最大文字数
MAX_CHARACTERS_ORGANIZATION_NAME = 32
MAX_CHARACTERS_PROJECT_NAME = 32
MAX_CHARACTERS_PROJECT_DESCRIPTION = 255
MAX_CHARACTERS_VECTOR_NAME = 32
MAX_CHARACTERS_VECTOR_ATTRIBUTION = 255
MAX_CHARACTERS_RASTER_NAME = 32
MAX_CHARACTERS_RASTER_ATTRIBUTION = 255
MAX_CHARACTERS_STYLEDMAP_NAME = 32
MAX_CHARACTERS_STYLEDMAP_ATTRIBUTION = 255
MAX_CHARACTERS_STYLEDMAP_DESCRIPTION = 255

# Kumoyのシステム上の制限
MAX_CHARACTERS_STRING_FIELD = 255
MAX_WKB_LENGTH = 10_000_000  # WKBのbase64エンコード後の最大文字列長

# ラスタ(COG)アップロードの上限。BIGTIFF を使わず classic GeoTIFF に収める方針
# のため、その4GiB上限を下回る4GB(10進)にキャップする（S3の単一PUT 5GiBにも収まる）。
# 上限手前〜4GiB の出力は変換後バイト数で弾く。4GiB を超える出力はそもそも
# classic TIFF に書けず変換段階で失敗し、これが物理的な天井として働く。
MAX_RASTER_UPLOAD_BYTES = 4_000_000_000

# 添付カラム（kumoy-services の docs/attachment-adr.md）。
# サーバー上のカラム型 "attachment" を QGIS では typeName で見分ける（値の型は String）
ATTACHMENT_TYPE_NAME = "ATTACHMENT"
# QgsExternalStorage の type。Attachment ウィジェットの StorageType に指定する
ATTACHMENT_STORAGE_TYPE = "kumoy"
# サーバー側の上限と同じ。超えるファイルは発行APIが拒否する
MAX_ATTACHMENT_BYTES = 20 * 1024 * 1024

# 予約しているカラム名の接頭辞
RESERVED_FIELD_NAME_PREFIX = "kumoy_"

# ドキュメントのURL
DOCUMENTATION_URL = "https://docs.kumoy.io/"

# OAuthクライアント（kumoy-services の docs/qgis-oauth.md）。
# "read qgis" はサーバー側でQGISで必要な操作だけに絞られたスコープ
OAUTH_CLIENT_ID = "kumoy-qgis"
OAUTH_SCOPE = "read qgis offline_access"
